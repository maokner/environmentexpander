import copy
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from expander import benchmark, model_cli
from expander.engine import dump
from expander.server import create_app


@pytest.fixture
def official_env():
    checkout = Path(__file__).resolve().parents[1] / "runs/tau-bench-upstream"
    if not checkout.exists():
        pytest.skip("Pinned upstream checkout is required for benchmark integration tests")
    pytest.importorskip("litellm")
    return checkout, benchmark.upstream(checkout)


def test_official_checker_rejects_noop_and_partial_and_preserves_inputs(official_env):
    checkout, env = official_env
    initial = copy.deepcopy(env.data)
    assert benchmark.evaluate(checkout, initial, initial, [])["reward"] == 0
    candidate = copy.deepcopy(initial)
    actions = env.task.actions
    env.tools_map[actions[0].name].invoke(candidate, **actions[0].kwargs)
    assert (
        benchmark.evaluate(checkout, initial, candidate, [actions[0].model_dump()])["reward"] == 0
    )
    for action in actions[1:]:
        env.tools_map[action.name].invoke(candidate, **action.kwargs)
    expected = copy.deepcopy(candidate)
    assert (
        benchmark.evaluate(checkout, initial, candidate, [a.model_dump() for a in actions])[
            "reward"
        ]
        == 1
    )
    assert candidate == expected
    assert env.data == initial


def test_stop_reward_cannot_replace_failed_rollout_with_gold(official_env, tmp_path, monkeypatch):
    checkout, env = official_env
    dump(tmp_path / "original.json", env.data)
    decisions = iter(
        [
            benchmark.Decision(
                kind="program",
                code=f"value=cancel_pending_order(order_id={a.kwargs['order_id']!r}, reason='no longer needed')\nresult={{'value':value}}",
            )
            for a in env.task.actions
        ]
        + [benchmark.Decision(kind="message", message="Both orders are cancelled.")]
    )
    replies = iter(["Cancel my pending orders.", "###STOP###"])

    def fake_call(prompt, schema, *args, **kwargs):
        if schema is benchmark.UserMessage:
            return benchmark.UserMessage(message=next(replies))
        return next(decisions)

    monkeypatch.setattr(model_cli, "call", fake_call)
    benchmark.run_condition(checkout, tmp_path, "original")
    report = json.loads((tmp_path / "original/report.json").read_text())
    assert report["completed"]
    assert report["official_check"]["reward"] == 0
    assert all(c["after"]["cancel_reason"] == "no longer needed" for c in report["changes"])


def test_metrics_expose_broken_relationships():
    data = {
        "users": {},
        "products": {},
        "orders": {
            "x": {"user_id": "missing", "status": "pending", "items": [{"product_id": "missing"}]}
        },
    }
    metrics = benchmark.data_metrics(data)
    assert (
        metrics["orphan_order_users"]
        == metrics["missing_user_order_links"]
        == metrics["missing_products"]
        == 1
    )


def test_benchmark_web_reads_and_replays_real_saved_program(official_env, tmp_path):
    checkout, env = official_env
    initial = copy.deepcopy(env.data)
    final = copy.deepcopy(initial)
    transcript = []
    for action in env.task.actions:
        env.tools_map[action.name].invoke(final, **action.kwargs)
        args = ",".join(f"{k}={v!r}" for k, v in action.kwargs.items())
        transcript.append(
            {"kind": "program", "code": f"value={action.name}({args})\nresult={{'value':value}}"}
        )
    directory = tmp_path / "case"
    (directory / "expanded").mkdir(parents=True)
    dump(directory / "task.json", env.task.model_dump())
    dump(directory / "preparation.json", {"checkout": str(checkout)})
    dump(directory / "expanded.json", initial)
    dump(directory / "expanded/report.json", {"transcript": transcript})
    dump(directory / "expanded/final.json", final)
    with TestClient(create_app(tmp_path / "web", benchmark_run=directory)) as client:
        assert client.get("/benchmark.html").status_code == 200
        assert client.get("/api/benchmark").json()["conditions"]["expanded"]["status"] == "complete"
        response = client.post("/api/benchmark/expanded/replay")
        assert response.status_code == 200
        replay = response.json()
        assert replay["official_check"]["reward"] == 1
        assert replay["matches_recorded_state"]
        assert len(replay["tool_calls"]) == 2
        assert client.get("/api/benchmark/download/task.json").status_code == 200
        assert client.get("/api/benchmark/download/unknown.json").status_code == 404
        assert client.post("/api/benchmark/wrong/replay").status_code == 404
        assert (
            client.post(
                "/api/benchmark/expanded/replay", headers={"Origin": "https://untrusted.example"}
            ).status_code
            == 403
        )
    assert json.loads((directory / "expanded.json").read_text()) == initial
