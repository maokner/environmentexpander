"""Structured generation through an explicitly configured HTTP gateway."""

import json
import os
import threading
import time
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from pydantic import ValidationError


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_stream(response):
    """Collect structured content, discarding reasoning deltas and bounding SSE bytes."""
    content, content_bytes, received = [], 0, 0
    model = usage = finish = None
    while True:
        line = response.readline(262145)
        if not line:
            break
        received += len(line)
        if len(line) > 262144 or received > 64_000_000:
            raise ValueError("Gateway stream exceeded the size limit")
        if not line.startswith(b"data:"):
            continue
        payload = line[5:].strip()
        if payload == b"[DONE]":
            break
        try:
            event = json.loads(payload)
            if event.get("error"):
                raise ValueError("Gateway stream reported an error")
            model = event.get("model") or model
            usage = event.get("usage") or usage
            choices = event.get("choices") or []
            if choices:
                choice = choices[0]
                finish = choice.get("finish_reason") or finish
                text = (choice.get("delta") or {}).get("content")
                if text is not None:
                    if not isinstance(text, str):
                        raise ValueError("Gateway stream returned invalid content")
                    content_bytes += len(text.encode())
                    if content_bytes > 2_000_000:
                        raise ValueError("Gateway response exceeded the size limit")
                    content.append(text)
        except (json.JSONDecodeError, UnicodeDecodeError, AttributeError, KeyError, TypeError):
            raise ValueError("Gateway returned an invalid stream") from None
    return {
        "model": model,
        "usage": usage,
        "choices": [{"finish_reason": finish, "message": {"content": "".join(content)}}],
    }


_PACE_LOCK = threading.Lock()
_LAST_START = [float("-inf")]


def setting(name, default, parse, low, high):
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = parse(raw)
    except ValueError:
        raise ValueError(f"{name} must be a number") from None
    if not low <= value <= high:
        raise ValueError(f"{name} must be between {low} and {high}")
    return value


def pace(rpm):
    """Wait so request starts in this process are at least 60 / ``rpm`` seconds apart."""
    if rpm is None:
        return
    with _PACE_LOCK:
        wait = _LAST_START[0] + 60 / rpm - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _LAST_START[0] = time.monotonic()


def retry_after(exc, rpm):
    """Seconds to wait after HTTP 429: the server's Retry-After, else one pacing interval."""
    try:
        seconds = float(exc.headers.get("Retry-After", ""))
    except (TypeError, ValueError, AttributeError):
        seconds = 60 / rpm if rpm else 60
    return min(max(seconds, 1), 300)


def generate(prompt, output_model, timeout, *, max_tokens_override=None, temperature=None):
    from .config import load_project_env

    load_project_env()
    key = os.environ.get("EXPANDER_GATEWAY_API_KEY", "").strip()
    base_url = os.environ.get("EXPANDER_GATEWAY_BASE_URL", "").strip().rstrip("/")
    model = os.environ.get("EXPANDER_GATEWAY_MODEL", "deepseek-flash").strip()
    try:
        max_tokens = (
            int(os.environ.get("EXPANDER_GATEWAY_MAX_TOKENS", "8192"))
            if max_tokens_override is None
            else int(max_tokens_override)
        )
    except ValueError:
        raise ValueError("EXPANDER_GATEWAY_MAX_TOKENS must be an integer") from None
    if not 1 <= max_tokens <= 65536:
        raise ValueError("EXPANDER_GATEWAY_MAX_TOKENS must be between 1 and 65536")
    if not key or not base_url or not model:
        raise ValueError("Set EXPANDER_GATEWAY_API_KEY and EXPANDER_GATEWAY_BASE_URL")
    if not model.lower().startswith("deepseek"):
        raise ValueError(f"Generation uses DeepSeek only; EXPANDER_GATEWAY_MODEL is {model!r}")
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
    if temperature is not None:
        if type(temperature) not in {int, float} or not 0 <= temperature <= 2:
            raise ValueError("temperature must be between 0 and 2")
        body["temperature"] = temperature
    thinking = os.environ.get("EXPANDER_GATEWAY_THINKING", "").strip()
    if thinking:
        if thinking not in {"enabled", "disabled"}:
            raise ValueError("EXPANDER_GATEWAY_THINKING must be enabled or disabled")
        body["thinking"] = {"type": thinking}
    streaming = os.environ.get("EXPANDER_GATEWAY_STREAM", "0") == "1"
    if streaming:
        body.update(stream=True, stream_options={"include_usage": True})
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
    # Keys with a requests-per-minute quota: pace request starts and retry rate refusals.
    rpm = setting("EXPANDER_GATEWAY_RPM", None, float, 0.1, 10_000)
    retries = setting("EXPANDER_GATEWAY_RATE_RETRIES", 5, int, 0, 20)
    for attempt in range(retries + 1):
        pace(rpm)
        try:
            with build_opener(NoRedirects()).open(request, timeout=timeout) as response:
                if streaming:
                    envelope = read_stream(response)
                    raw = b""
                else:
                    raw = response.read(2_000_001)
            break
        except HTTPError as exc:
            if exc.code == 429 and attempt < retries:
                time.sleep(retry_after(exc, rpm))
                continue
            # Upstream error bodies can contain credentials or request headers.
            raise ValueError(f"Gateway request failed with HTTP {exc.code}") from None
        except (URLError, TimeoutError, OSError, HTTPException):
            raise ValueError("Gateway connection failed or timed out") from None
    if len(raw) > 2_000_000:
        raise ValueError("Gateway response exceeded the size limit")
    try:
        if not streaming:
            envelope = json.loads(raw)
        choice = envelope["choices"][0]
        if choice.get("finish_reason") != "stop":
            raise ValueError("Gateway generation did not finish normally; no result was accepted")
        payload = json.loads(choice["message"]["content"])
        metadata = {
            "modelUsage": {envelope.get("model") or model: {"modelCalls": 1}},
            "usage": envelope.get("usage"),
            "generation_settings": {
                "model": model,
                "base_url": base_url,
                "max_tokens": max_tokens,
                "stream": streaming,
                "thinking": thinking or "provider_default",
                "temperature": temperature if temperature is not None else "provider_default",
            },
        }
    except (
        AttributeError,
        KeyError,
        IndexError,
        TypeError,
        UnicodeDecodeError,
        json.JSONDecodeError,
    ):
        raise ValueError("Gateway did not return valid structured output") from None
    try:
        result = output_model.model_validate(payload)
    except ValidationError as exc:
        # Keep the rejected output and its usage so callers can log what the model proposed.
        exc.model_output, exc.model_envelope = payload, metadata
        raise
    return result, metadata
