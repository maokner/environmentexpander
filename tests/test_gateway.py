import io
import json
from urllib.error import HTTPError

import pytest

from expander import gateway, model_cli


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv("EXPANDER_GATEWAY_BASE_URL", "https://gateway.example/v1")
    monkeypatch.setenv("EXPANDER_GATEWAY_API_KEY", "test-secret")
    monkeypatch.setenv("EXPANDER_GATEWAY_MODEL", "test-model")


def response(content='{"values": ["valid"]}', finish="stop"):
    return {
        "model": "reported-model",
        "choices": [{"finish_reason": finish, "message": {"content": content}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    }


def stub(monkeypatch, envelope):
    class Opener:
        def open(self, request, timeout):
            assert request.full_url == "https://gateway.example/v1/chat/completions"
            assert request.get_header("Authorization") == "Bearer test-secret"
            body = json.loads(request.data)
            assert body["model"] == "test-model"
            assert body["response_format"] == {"type": "json_object"}
            assert "schema" in body["messages"][0]["content"]
            assert timeout == 7
            return io.BytesIO(json.dumps(envelope).encode())

    monkeypatch.setattr(gateway, "build_opener", lambda *args: Opener())


def test_gateway_validates_and_logs_provenance(configured, monkeypatch, tmp_path):
    stub(monkeypatch, response())
    result = model_cli.call("Generate text", model_cli.TextBatch, tmp_path, 7, "gateway")
    assert result.values == ["valid"]
    logged = (tmp_path / "calls.jsonl").read_text()
    assert "test-secret" not in logged
    entry = json.loads(logged)
    assert entry["backend"] == "gateway"
    assert entry["model_usage"] == {"reported-model": {"modelCalls": 1}}
    assert entry["usage"]["completion_tokens"] == 5


@pytest.mark.parametrize(
    "envelope",
    [
        response(finish="length"),
        response(content="not json"),
        {},
        response(content="null"),
        {"choices": [None]},
    ],
)
def test_invalid_output_is_not_published(configured, monkeypatch, tmp_path, envelope):
    stub(monkeypatch, envelope)
    with pytest.raises(ValueError):
        model_cli.call("Generate text", model_cli.TextBatch, tmp_path, 7, "gateway")
    assert not (tmp_path / "calls.jsonl").exists()


def test_http_error_is_sanitized(configured, monkeypatch):
    class Opener:
        def open(self, request, timeout):
            raise HTTPError(request.full_url, 401, "test-secret", {}, None)

    monkeypatch.setattr(gateway, "build_opener", lambda *args: Opener())
    with pytest.raises(ValueError, match="^Gateway request failed with HTTP 401$"):
        gateway.generate("test", model_cli.TextBatch, 7)


def test_missing_key_fails_before_network(configured, monkeypatch):
    monkeypatch.delenv("EXPANDER_GATEWAY_API_KEY")
    with pytest.raises(ValueError, match="Set EXPANDER_GATEWAY_API_KEY"):
        gateway.generate("test", model_cli.TextBatch, 7)


@pytest.mark.parametrize("url", ["http://example.com/v1", "https://secret@example.com/v1"])
def test_unsafe_base_url_is_rejected(configured, monkeypatch, url):
    monkeypatch.setenv("EXPANDER_GATEWAY_BASE_URL", url)
    with pytest.raises(ValueError, match="HTTPS without embedded credentials"):
        gateway.generate("test", model_cli.TextBatch, 7)


def test_redirects_are_not_followed():
    assert gateway.NoRedirects().redirect_request(None, None, 302, "", {}, "https://other") is None
