import io
import json
from urllib.error import HTTPError

import pytest

from expander import gateway, model_cli


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv("EXPANDER_GATEWAY_BASE_URL", "https://gateway.example/v1")
    monkeypatch.setenv("EXPANDER_GATEWAY_API_KEY", "test-secret")
    monkeypatch.setenv("EXPANDER_GATEWAY_MODEL", "deepseek-test")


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
            assert body["model"] == "deepseek-test"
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


def test_streamed_structured_output_preserves_usage_and_discards_reasoning(
    configured, monkeypatch, tmp_path
):
    monkeypatch.setenv("EXPANDER_GATEWAY_STREAM", "1")
    frames = [
        {
            "model": "reported-model",
            "choices": [{"delta": {"reasoning_content": "internal text"}, "finish_reason": None}],
        },
        {"choices": [{"delta": {"content": '{"values":'}, "finish_reason": None}]},
        {"choices": [{"delta": {"content": '["valid"]}'}, "finish_reason": "stop"}]},
        {"choices": [], "usage": {"total_tokens": 17, "completion_tokens": 7}},
    ]
    stream = (
        b"".join(b"data: " + json.dumps(frame).encode() + b"\n\n" for frame in frames)
        + b"data: [DONE]\n\n"
    )

    class Opener:
        def open(self, request, timeout):
            body = json.loads(request.data)
            assert body["stream"] and body["stream_options"]["include_usage"]
            return io.BytesIO(stream)

    monkeypatch.setattr(gateway, "build_opener", lambda *args: Opener())
    result = model_cli.call("test", model_cli.TextBatch, tmp_path, 7, "gateway")
    assert result.values == ["valid"]
    log = (tmp_path / "calls.jsonl").read_text()
    assert "internal text" not in log
    assert json.loads(log)["usage"]["total_tokens"] == 17


@pytest.mark.parametrize("finish", [None, "length"])
def test_partial_stream_is_not_accepted(configured, monkeypatch, tmp_path, finish):
    monkeypatch.setenv("EXPANDER_GATEWAY_STREAM", "1")
    frame = {"choices": [{"delta": {"content": '{"values":["valid"]}'}, "finish_reason": finish}]}

    class Opener:
        def open(self, request, timeout):
            return io.BytesIO(b"data: " + json.dumps(frame).encode() + b"\n\ndata: [DONE]\n\n")

    monkeypatch.setattr(gateway, "build_opener", lambda *args: Opener())
    with pytest.raises(ValueError, match="did not finish normally"):
        model_cli.call("test", model_cli.TextBatch, tmp_path, 7, "gateway")
    assert not (tmp_path / "calls.jsonl").exists()


@pytest.mark.parametrize("thinking", ["enabled", "disabled"])
def test_gateway_records_explicit_thinking_setting(configured, monkeypatch, tmp_path, thinking):
    monkeypatch.setenv("EXPANDER_GATEWAY_THINKING", thinking)

    class Opener:
        def open(self, request, timeout):
            assert json.loads(request.data)["thinking"] == {"type": thinking}
            return io.BytesIO(json.dumps(response()).encode())

    monkeypatch.setattr(gateway, "build_opener", lambda *args: Opener())
    model_cli.call("test", model_cli.TextBatch, tmp_path, 7, "gateway")
    entry = json.loads((tmp_path / "calls.jsonl").read_text())
    assert entry["generation_settings"]["thinking"] == thinking
    assert "test-secret" not in json.dumps(entry)


def test_invalid_thinking_setting_fails_before_request(configured, monkeypatch):
    monkeypatch.setenv("EXPANDER_GATEWAY_THINKING", "invalid")
    with pytest.raises(ValueError, match="must be enabled or disabled"):
        gateway.generate("test", model_cli.TextBatch, 7)


def test_gateway_logs_schema_invalid_output_and_usage_without_accepting(
    configured, monkeypatch, tmp_path
):
    stub(monkeypatch, response(content='{"values": [1]}'))
    with pytest.raises(ValueError, match="values"):
        model_cli.call("Generate text", model_cli.TextBatch, tmp_path, 7, "gateway")
    assert not (tmp_path / "calls.jsonl").exists()
    logged = (tmp_path / "rejected-calls.jsonl").read_text()
    assert "test-secret" not in logged
    entry = json.loads(logged)
    assert entry["rejected_output"] == {"values": [1]}
    assert entry["usage"]["completion_tokens"] == 5
    assert entry["validation_errors"][0]["loc"] == ["values", 0]


@pytest.mark.parametrize("model", ["gpt-5", "claude-opus-5-5", "grok-4"])
def test_gateway_refuses_non_deepseek_models_before_request(configured, monkeypatch, model):
    monkeypatch.setenv("EXPANDER_GATEWAY_MODEL", model)
    monkeypatch.setattr(gateway, "build_opener", lambda *args: pytest.fail("request was sent"))
    with pytest.raises(ValueError, match="DeepSeek only"):
        model_cli.call("prompt", model_cli.TextBatch, backend="gateway")


def test_every_default_generation_backend_is_deepseek_gateway():
    import inspect

    from expander import benchmark, recipe, retail_ptc
    from expander.ptc import demo
    from expander.server import RecommendRequest, create_app
    from expander.spec import Recipe

    assert Recipe.model_fields["backend"].default == "gateway"
    assert RecommendRequest().backend == "gateway"
    for function in (
        model_cli.call,
        recipe.recommend,
        create_app,
        benchmark.run_condition,
        retail_ptc.run,
        demo.run,
    ):
        assert inspect.signature(function).parameters["backend"].default == "gateway"


def test_rate_refusals_are_paced_and_retried(configured, monkeypatch):
    """With EXPANDER_GATEWAY_RPM set, requests are spaced and HTTP 429 is retried."""
    monkeypatch.setenv("EXPANDER_GATEWAY_RPM", "2")
    monkeypatch.setenv("EXPANDER_GATEWAY_RATE_RETRIES", "2")
    clock, sleeps, attempts = [100.0], [], []
    monkeypatch.setattr(gateway.time, "monotonic", lambda: clock[0])

    def sleep(seconds):
        sleeps.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(gateway.time, "sleep", sleep)
    monkeypatch.setattr(gateway, "_LAST_START", [float("-inf")])

    class Opener:
        def open(self, request, timeout):
            attempts.append(clock[0])
            if len(attempts) == 1:
                raise HTTPError(request.full_url, 429, "Too Many", {"Retry-After": "7"}, None)
            return io.BytesIO(json.dumps(response()).encode())

    monkeypatch.setattr(gateway, "build_opener", lambda *args: Opener())
    result, _ = gateway.generate("prompt", model_cli.TextBatch, 7)
    assert result.values == ["valid"]
    # The refusal waits Retry-After, then the retry still keeps 30 seconds after the first start.
    assert sleeps == [7, 23] and attempts == [100.0, 130.0]
    attempts.clear()

    class Refusing:
        def open(self, request, timeout):
            attempts.append(clock[0])
            raise HTTPError(request.full_url, 429, "Too Many", {}, None)

    monkeypatch.setattr(gateway, "build_opener", lambda *args: Refusing())
    with pytest.raises(ValueError, match="HTTP 429"):
        gateway.generate("prompt", model_cli.TextBatch, 7)
    assert len(attempts) == 3
    monkeypatch.setenv("EXPANDER_GATEWAY_RPM", "0")
    with pytest.raises(ValueError, match="between"):
        gateway.generate("prompt", model_cli.TextBatch, 7)
