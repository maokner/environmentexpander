"""Structured generation through an explicitly configured HTTP gateway."""

import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def generate(prompt, output_model, timeout):
    key = os.environ.get("EXPANDER_GATEWAY_API_KEY", "").strip()
    base_url = os.environ.get("EXPANDER_GATEWAY_BASE_URL", "").strip().rstrip("/")
    model = os.environ.get("EXPANDER_GATEWAY_MODEL", "deepseek-flash").strip()
    try:
        max_tokens = int(os.environ.get("EXPANDER_GATEWAY_MAX_TOKENS", "8192"))
    except ValueError:
        raise ValueError("EXPANDER_GATEWAY_MAX_TOKENS must be an integer") from None
    if not 1 <= max_tokens <= 65536:
        raise ValueError("EXPANDER_GATEWAY_MAX_TOKENS must be between 1 and 65536")
    if not key or not base_url or not model:
        raise ValueError("Set EXPANDER_GATEWAY_API_KEY and EXPANDER_GATEWAY_BASE_URL")
    url = urlsplit(base_url)
    if url.scheme != "https" or not url.hostname or url.username or url.password:
        raise ValueError("Gateway base URL must use HTTPS without embedded credentials")
    if url.query or url.fragment:
        raise ValueError("Gateway base URL must not contain a query or fragment")
    body = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": "Return only a JSON object matching this schema:\n"
                + json.dumps(output_model.model_json_schema()),
            },
            {"role": "user", "content": prompt},
        ],
        "response_format": {"type": "json_object"},
        "max_tokens": max_tokens,
    }
    request = Request(
        base_url + "/chat/completions",
        data=json.dumps(body).encode(),
        headers={
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
            "User-Agent": "environmentexpander/0.1",
        },
        method="POST",
    )
    try:
        with build_opener(NoRedirects()).open(request, timeout=timeout) as response:
            raw = response.read(2_000_001)
    except HTTPError as exc:
        # Upstream error bodies can contain credentials or request headers.
        raise ValueError(f"Gateway request failed with HTTP {exc.code}") from None
    except (URLError, TimeoutError, OSError):
        raise ValueError("Gateway connection failed or timed out") from None
    if len(raw) > 2_000_000:
        raise ValueError("Gateway response exceeded the size limit")
    try:
        envelope = json.loads(raw)
        choice = envelope["choices"][0]
        if choice.get("finish_reason") != "stop":
            raise ValueError("Gateway generation did not finish normally; no result was accepted")
        payload = json.loads(choice["message"]["content"])
        result = output_model.model_validate(payload)
    except (
        AttributeError,
        KeyError,
        IndexError,
        TypeError,
        UnicodeDecodeError,
        json.JSONDecodeError,
    ):
        raise ValueError("Gateway did not return valid structured output") from None
    return result, {
        "modelUsage": {envelope.get("model") or model: {"modelCalls": 1}},
        "usage": envelope.get("usage"),
    }
