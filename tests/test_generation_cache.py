import json

import pytest

from expander import model_cli


def test_validated_cache_replays_without_inference_and_does_not_double_count_usage(
    tmp_path, monkeypatch
):
    calls = []

    def generate(prompt, schema, timeout):
        calls.append(prompt)
        return schema(values=["A"]), {
            "modelUsage": {"deepseek-test": {"modelCalls": 1}},
            "usage": {"total_tokens": 9},
        }

    monkeypatch.setenv("EXPANDER_GATEWAY_BASE_URL", "https://gateway.example:8443/v1")
    monkeypatch.setenv("EXPANDER_GATEWAY_MODEL", "deepseek-test")
    monkeypatch.setenv("EXPANDER_GATEWAY_API_KEY", "never-store-this-secret")
    from expander import gateway

    monkeypatch.setattr(gateway, "generate", generate)
    for _ in range(2):
        assert model_cli.call(
            "same request",
            model_cli.TextBatch,
            tmp_path / "logs",
            backend="gateway",
            cache_dir=tmp_path / "cache",
        ).values == ["A"]
    assert len(calls) == 1
    entries = [
        json.loads(line) for line in (tmp_path / "logs/calls.jsonl").read_text().splitlines()
    ]
    assert entries[1]["cache_hit"] and entries[1]["usage"] is None
    assert entries[1]["model_usage"]["deepseek-test"]["modelCalls"] == 0
    assert "never-store-this-secret" not in next((tmp_path / "cache").glob("*.json")).read_text()
    monkeypatch.setenv("EXPANDER_GATEWAY_MODEL", "deepseek-other")
    model_cli.call(
        "same request", model_cli.TextBatch, backend="gateway", cache_dir=tmp_path / "cache"
    )
    assert len(calls) == 2


def test_corrupt_cache_does_not_publish_an_altered_response(tmp_path, monkeypatch):
    from expander import gateway

    monkeypatch.setattr(gateway, "generate", lambda p, s, t: (s(values=["A"]), {}))
    model_cli.call("request", model_cli.TextBatch, backend="gateway", cache_dir=tmp_path)
    path = next(tmp_path.glob("*.json"))
    entry = json.loads(path.read_text())
    entry["result"]["values"] = ["tampered"]
    path.write_text(json.dumps(entry))
    with pytest.raises(ValueError, match="integrity check failed"):
        model_cli.call("request", model_cli.TextBatch, backend="gateway", cache_dir=tmp_path)
