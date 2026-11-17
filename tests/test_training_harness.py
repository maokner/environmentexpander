"""Outcome, reward, persistence and learner-contract checks without model execution."""

import copy
import json
import math
import sqlite3
from pathlib import Path

import pytest

from training.batches import (
    TokenData,
    clipped_objective_statistics,
    grpo_groups,
    sft_labels,
)
from training.episode import TrainingEpisode
from training.policies import ScriptedPolicy
from training.rewards import calculate_reward, evaluate
from training.runner import export_sft
from training.store import RolloutStore
from training.tasks import Task, load_tasks, prepare


@pytest.fixture
def retail():
    task = Task(
        task_id="task",
        lineage_id="lineage",
        split="train",
        domain="retail",
        snapshot="/synthetic",
        snapshot_manifest_hash="manifest",
        initial_state_hash="state",
        request="Cancel all my pending orders because I ordered by mistake.",
        public_context={"email": "test@fastmail.com"},
        customer_id="customer",
        records=["order"],
        reason="ordered by mistake",
    )
    initial = {
        "users": {
            "customer": {
                "email": "test@fastmail.com",
                "orders": ["order"],
                "payment_methods": {"gift": {"source": "gift_card", "balance": 4.25}},
            }
        },
        "orders": {
            "order": {
                "user_id": "customer",
                "status": "pending",
                "cancel_reason": None,
                "payment_history": [
                    {"transaction_type": "payment", "amount": 12.75, "payment_method_id": "gift"}
                ],
            }
        },
        "products": {"unrelated": {"price": 10}},
    }
    final = copy.deepcopy(initial)
    final["orders"]["order"].update(status="cancelled", cancel_reason="ordered by mistake")
    final["orders"]["order"]["payment_history"].append(
        {"transaction_type": "refund", "amount": 12.75, "payment_method_id": "gift"}
    )
    final["users"]["customer"]["payment_methods"]["gift"]["balance"] = 17.0
    claims = {"record_ids": ["order"], "refund_total": 12.75}
    return task, initial, final, claims


def verify(retail, **overrides):
    task, initial, final, claims = retail
    args = {
        "task": task,
        "initial": initial,
        "final": final,
        "claims": claims,
        "finished": True,
        "policy_violations": [],
    }
    return evaluate(**(args | overrides))


def test_verifier_checks_ledger_balance_unrelated_state_and_claims(retail):
    assert verify(retail)["passed"]
    assert not verify(retail, final=retail[1])["passed"]
    assert not verify(retail, final=None)["state_known"]
    assert not verify(retail, finished=False)["passed"]
    assert not verify(retail, policy_violations=[{"code": "confirmation"}])["passed"]
    for claims in (
        {},
        {"record_ids": ["order", "order"], "refund_total": 12.75},
        {"record_ids": ["order"], "refund_total": 12.74},
        {"record_ids": [{}], "refund_total": 12.75},
    ):
        assert not verify(retail, claims=claims)["passed"]
    for mutation in ("ledger", "balance", "unrelated"):
        final = copy.deepcopy(retail[2])
        if mutation == "ledger":
            final["orders"]["order"]["payment_history"][-1]["amount"] = 12.74
        elif mutation == "balance":
            final["users"]["customer"]["payment_methods"]["gift"]["balance"] = 16.99
        else:
            final["products"]["unrelated"]["price"] = 11
        outcome = verify(retail, final=final)
        assert outcome["targets_cancelled"] and not outcome["passed"]


def test_reward_components_are_recomputable_and_missing_tokens_are_unknown(retail):
    metrics = {"policy_violations": 2, "tool_errors": 1, "completion_tokens": 10}
    result = calculate_reward(
        verify(retail),
        metrics,
        {"policy_violation": -0.1, "tool_error": -0.2, "completion_token": -0.01},
    )
    assert result["reward"] == pytest.approx(0.5)
    assert result["reward"] == sum(result["terms"].values())
    with pytest.raises(ValueError, match="actual recorded"):
        calculate_reward(verify(retail), {}, {"completion_token": -0.01})
    with pytest.raises(ValueError):
        calculate_reward(verify(retail), {}, {"success": float("inf")})
    with pytest.raises(ValueError):
        calculate_reward(verify(retail), {}, {"policy_violation": 1})


def test_authentication_confirmation_and_mutation_scope_guards(retail):
    episode = TrainingEpisode.__new__(TrainingEpisode)
    episode.task, episode._initial = retail[:2]
    episode._violations, episode._turns = [], 0
    episode._authenticated = False
    episode._inspected, episode._confirmed, episode._completed = set(), set(), set()
    with pytest.raises(ValueError, match="authenticate before access"):
        episode._guard("get_order_details", {"order_id": "order"})
    episode._authenticated = True
    episode._inspected.add("order")
    args = {"order_id": "order", "reason": "ordered by mistake"}
    with pytest.raises(ValueError, match="explicit confirmation"):
        episode._guard("cancel_pending_order", args)
    episode._confirmation_denials = 0
    from training.episode import RolloutAction

    decision = RolloutAction(
        kind="message",
        message="Confirm?",
        records=["order"],
        reason="ordered by mistake",
        confirmation_total=12.74,
    )
    assert "No." in episode._user_reply(decision)["message"]
    assert not episode._confirmed
    decision.confirmation_total = 12.75
    assert "Yes" in episode._user_reply(decision)["message"]
    episode._guard("cancel_pending_order", args)
    with pytest.raises(ValueError, match="mutation outside"):
        episode._guard("modify_user_address", {"user_id": "customer"})
    with pytest.raises(ValueError, match="incorrect cancellation reason"):
        episode._guard("cancel_pending_order", args | {"reason": "no longer needed"})


def tokens():
    return {
        "prompt_ids": [1, 2],
        "response_ids": [3, 4],
        "response_mask": [1, 0],
        "rollout_logprobs": [-1.0, -2.0],
        "policy_revision": "checkpoint-sha",
        "tokenizer_hash": "tokenizer-sha",
    }


def learner(reward=1.0):
    return {
        "policy_source": "learner",
        "eligible_for_rl": True,
        "split": "train",
        "group_id": "group",
        "task_id": "task",
        "mode": "direct",
        "metrics": {"initial_state_hash": "state"},
        "behavior_policy_revision": "checkpoint-sha",
        "reward": reward,
        "rollout_id": str(reward),
        "policy_samples": [{"token_data": tokens()}],
    }


def test_grpo_group_advantages_and_exact_response_masks():
    group = grpo_groups([learner(1), learner(0)])[0]
    assert group["learning_signal"] and group["reward_std"] == 0.5
    assert group["sequences"][0]["advantage"] == pytest.approx(1)
    assert group["sequences"][1]["advantage"] == pytest.approx(-1)
    assert group["sequences"][0]["loss_mask"] == [0, 0, 1, 0]
    assert group["sequences"][0]["old_logprobs"] == [0, 0, -1, -2]
    assert not grpo_groups([learner(1), learner(1) | {"rollout_id": "another"}])[0][
        "learning_signal"
    ]


@pytest.mark.parametrize("change", ["teacher", "dev", "revision", "state", "tokenizer", "nan"])
def test_grpo_rejects_nonlearner_and_incompatible_members(change):
    a, b = learner(1), learner(0)
    if change == "teacher":
        b["policy_source"] = "teacher_gateway"
    elif change == "dev":
        b["split"] = "dev"
    elif change == "revision":
        b["behavior_policy_revision"] = "another-checkpoint"
    elif change == "state":
        b["metrics"]["initial_state_hash"] = "another-state"
    elif change == "tokenizer":
        b["policy_samples"][0]["token_data"]["tokenizer_hash"] = "another-tokenizer"
    else:
        b["reward"] = float("nan")
    with pytest.raises(ValueError):
        grpo_groups([a, b])


def test_token_alignment_and_loss_diagnostics_ignore_environment_tokens():
    assert sft_labels([10, 20, 30], [0, 1, 1], [1, 1, 0]) == [-100, 20, -100]
    with pytest.raises(ValueError):
        TokenData.model_validate(tokens() | {"response_mask": [1]})
    with pytest.raises(ValueError):
        TokenData.model_validate(tokens() | {"rollout_logprobs": [0.1, -1.0]})
    # The masked token has nonsensical values and cannot affect the objective.
    result = clipped_objective_statistics(
        [math.log(1.5) - 1, math.log(0.5) - 1, float("nan")],
        [-1, -1, float("nan")],
        [1, -1, 100],
        [1, 1, 0],
    )
    assert result["policy_loss"] == pytest.approx(-0.2)
    assert result["clip_fraction"] == 1
    assert result["generated_token_count"] == 2


def record():
    return {
        "reward": 1.0,
        "domain": "retail",
        "mode": "direct",
        "policy_source": "teacher_gateway",
        "split": "train",
        "policy_error": None,
        "verification": {"passed": True},
        "metrics": {
            "tool_errors": 0,
            "invalid_actions": 0,
            "policy_violations": 0,
            "completion_tokens": 10,
        },
        "protocol": "json_action_v1",
        "rollout_id": "done",
        "messages": [
            {"role": "system", "content": "policy"},
            {"role": "assistant", "content": "{}"},
            {"role": "user", "content": "tool output"},
        ],
        "message_sources": ["system", "policy", "simulator_or_tool"],
    }


def test_store_keeps_partial_steps_and_exports_only_valid_training_sources(tmp_path, retail):
    root = tmp_path / "run"
    with RolloutStore(root) as store:
        store.start_run("run", {})
        for rid in ("done", "interrupted", "scripted", "dev"):
            store.start_episode(rid, "run", retail[0], "group", 0, "direct", "model", "learner")
        store.step("interrupted", 0, {"action": {"kind": "message"}})
        good = record()
        store.finish("done", good)
        store.finish("scripted", good | {"policy_source": "scripted"})
        store.finish("dev", good | {"split": "dev"})
        assert store.summary()["unfinished"] == 1
        with pytest.raises(ValueError, match="running"):
            store.finish("done", good)
    with sqlite3.connect(root / "statistics.sqlite") as db:
        assert (
            db.execute("SELECT status FROM episodes WHERE rollout_id='interrupted'").fetchone()[0]
            == "running"
        )
        assert db.execute("SELECT count(*) FROM steps").fetchone()[0] == 1
    # SQLite remains authoritative if a JSONL projection was interrupted or lost.
    (root / "rollouts.jsonl").unlink()
    result = export_sft(root, tmp_path / "sft.jsonl")
    assert result == {"accepted": 1, "excluded": 2}
    assert json.loads((tmp_path / "sft.jsonl").read_text())["message_loss_mask"] == [0, 1, 0]
    assert (root / "statistics.sqlite").stat().st_mode & 0o777 == 0o600


def test_split_leakage_and_invalid_preparation_fail_early(tmp_path, monkeypatch, retail):
    a = retail[0]
    b = a.model_copy(update={"task_id": "other", "split": "test", "lineage_id": "other"})
    manifest = tmp_path / "tasks.jsonl"
    manifest.write_text(a.model_dump_json() + "\n" + b.model_dump_json() + "\n")
    monkeypatch.setattr("training.tasks.file_hash", lambda _: "manifest")
    with pytest.raises(ValueError, match="Cross-split"):
        load_tasks(manifest)
    with pytest.raises(ValueError, match="positive"):
        prepare(tmp_path, tmp_path, tmp_path / "out", per_domain=0)


def test_infrastructure_abort_revokes_a_previously_completed_reward():
    episode = TrainingEpisode.__new__(TrainingEpisode)
    episode._done = True
    episode._result = {
        "reward": 1,
        "terms": {"success": 1},
        "metrics": {"termination": "finish"},
        "verification": {"passed": True},
    }
    result = episode.abort("malformed_learner_sample")
    assert result["reward"] is None and not result["verification"]["passed"]


def test_scripted_controls_cannot_silently_turn_into_success(retail):
    task, initial = retail[:2]
    with pytest.raises(ValueError, match="Unknown"):
        ScriptedPolicy(task, initial, "direct", "typo")
    with pytest.raises(ValueError, match="retail-only"):
        ScriptedPolicy(
            task.model_copy(update={"domain": "airline"}), initial, "direct", "wrong_reason"
        )


class FakeCore:
    """Synthetic protocol peer for runner failure tests; never executes an ML model."""

    def __init__(self, initial, *, fail=False, **kwargs):
        self.initial = initial
        self.fail = fail
        self.closed = False
        self.failed = False
        self.termination = None

    def reset(self, *args, **kwargs):
        self.closed = self.failed = False
        return {"policy": "Synthetic public policy", "tools": []}

    def export_state(self):
        from expander.environment import WorkerError

        if self.failed:
            raise WorkerError("Synthetic worker failure")
        return copy.deepcopy(self.initial)

    def statistics(self):
        return {
            "initial_state_hash": "state",
            "snapshot_manifest_hash": "manifest",
            "final_state_hash": None if self.failed else "state",
            "termination": self.termination,
            "action_errors": 0,
            "tool_errors": 0,
            "tool_attempts": 0,
        }

    def step(self, action):
        self.failed = self.fail
        self.termination = "worker_error" if self.fail else "finish"
        return {
            "observation": {"error": "failed"} if self.fail else {"finished": True},
            "terminated": True,
        }

    def trace_since(self, index=0):
        return []

    def close(self):
        self.closed = True


def synthetic_episode(retail, **kwargs):
    task, initial = retail[:2]
    return TrainingEpisode(
        task, "/synthetic", environment_factory=lambda *a, **k: FakeCore(initial, **k), **kwargs
    )


def test_episode_budgets_log_bounded_invalid_action_and_keep_zero_reward(retail):
    episode = synthetic_episode(retail, limits={"turns": 1, "action_bytes": 512})
    episode.reset()
    reply = episode.step({"kind": "message", "message": "x" * 10000})
    result = episode.result()
    assert reply["terminated"] and result["reward"] == 0
    assert result["metrics"]["truncated"] and result["metrics"]["truncated_actions"] == 1
    assert len(json.dumps(reply["step"])) < 2000
    assert episode._env.closed


def test_episode_worker_failure_is_not_a_negative_training_label(retail):
    task, initial = retail[:2]
    episode = TrainingEpisode(
        task, "/synthetic", environment_factory=lambda *a, **k: FakeCore(initial, fail=True, **k)
    )
    episode.reset()
    episode.step({"kind": "tool", "tool": "get_order_details", "arguments": {"order_id": "order"}})
    result = episode.result()
    assert result["reward"] is None and not result["verification"]["state_known"]
    assert result["metrics"]["termination"] == "worker_error"
    assert episode._env.closed


def test_runner_collects_injected_learner_without_leaking_private_task(
    tmp_path, retail, monkeypatch
):
    from training import runner
    from training.policies import PolicySample

    actual_episode = TrainingEpisode
    monkeypatch.setattr(
        runner,
        "TrainingEpisode",
        lambda task, checkout, **kwargs: actual_episode(
            task, checkout, environment_factory=lambda *a, **k: FakeCore(retail[1], **k), **kwargs
        ),
    )

    class SyntheticSampler:
        source, policy_id = "learner", "synthetic-test-only"

        def sample(self, messages, *, seed):
            assert all("/synthetic" not in message["content"] for message in messages)
            assert "expected_refund" not in json.dumps(messages)
            action = {"kind": "finish", "answer": "No action taken."}
            return PolicySample(
                action=action,
                text=json.dumps(action),
                token_data=tokens(),
                usage={"prompt_tokens": 2, "completion_tokens": 2},
            )

    with RolloutStore(tmp_path / "learner") as store:
        store.start_run("run", {})
        group = runner.collect_group(
            retail[0],
            "/synthetic",
            policy=SyntheticSampler(),
            python="unused",
            mode="direct",
            store=store,
            run_id="run",
            members=2,
        )
        assert group["excluded"] == 0 and len(group["groups"]) == 1
        assert not group["groups"][0]["learning_signal"]
        assert all(row["eligible_for_rl"] for row in group["rollouts"])
        assert store.summary()["completed"] == 2
        assert group["groups"][0]["sequences"][0]["loss_mask"] == [0, 0, 1, 0]


def test_runner_preserves_backend_failure_without_a_training_label(tmp_path, retail, monkeypatch):
    from training import runner

    monkeypatch.setattr(runner, "TrainingEpisode", lambda *a, **k: synthetic_episode(retail))

    class BrokenSampler:
        source, policy_id = "learner", "synthetic-broken"

        def sample(self, messages, *, seed):
            raise RuntimeError("Synthetic backend unavailable")

    with RolloutStore(tmp_path / "failure") as store:
        store.start_run("run", {})
        result = runner.run_episode(
            retail[0],
            "/synthetic",
            policy=BrokenSampler(),
            python="unused",
            mode="direct",
            store=store,
            run_id="run",
            group_id="group",
        )
        assert result["reward"] is None and not result["eligible_for_rl"]
        assert result["metrics"]["policy_samples"] == 1
        assert result["metrics"]["completion_tokens"] is None
        assert "unavailable" in result["policy_error"]
        summary = store.summary()["groups"]["retail/direct/learner"]
        assert summary["evaluated_episodes"] == 0 and summary["policy_backend_errors"] == 1


def test_airline_ownership_guard_handles_source_identifier_aliases(retail):
    episode = TrainingEpisode.__new__(TrainingEpisode)
    episode.task = retail[0].model_copy(update={"domain": "airline", "records": ["OWN"]})
    episode._initial = {
        "users": {"customer": {}},
        "reservations": {"OWN": {"user_id": "customer"}, "OTHEŔ": {"user_id": "another"}},
    }
    episode._turns, episode._violations = 0, []
    episode._inspected, episode._confirmed, episode._completed = {"OWN"}, {"OWN"}, set()
    episode._guard("cancel_reservation", {"reservation_id": " own "})
    with pytest.raises(ValueError, match="wrong customer access"):
        episode._guard("get_reservation_details", {"reservation_id": " othér "})


def test_summary_excludes_unknown_rewards_from_evaluated_success_rate(tmp_path, retail):
    with RolloutStore(tmp_path / "unknown-reward") as store:
        store.start_run("run", {})
        for rid in ("unknown", "failed"):
            store.start_episode(
                rid, "run", retail[0], "group", 0, "direct", "teacher", "teacher_gateway"
            )
        store.finish("unknown", record() | {"reward": None})
        store.finish("failed", record() | {"reward": 0, "verification": {"passed": False}})
        group = store.summary()["groups"]["retail/direct/teacher_gateway"]
        assert group["success_rate"] == 0.5
        assert group["evaluated_episodes"] == 1 and group["evaluated_success_rate"] == 0


def test_prepare_accepts_a_single_retail_snapshot_without_airline_artifacts(
    tmp_path, monkeypatch, retail
):
    import types

    root = tmp_path / "snapshot"
    root.mkdir()
    (root / "manifest.json").write_text('{"domain":"retail"}')
    checkout = tmp_path / "upstream"
    source = checkout / "data/tau2/domains/retail"
    source.mkdir(parents=True)
    (source / "db.json").write_text('{"users":{}}')
    snapshot = types.SimpleNamespace(
        state=retail[1], revision="a" * 40, manifest_hash="manifest", runtime_hash="state"
    )
    seen = []

    def load(path, source):
        seen.append(Path(path))
        return snapshot

    monkeypatch.setattr("training.tasks.load_snapshot", load)
    tasks = prepare(root, checkout, tmp_path / "tasks.jsonl", per_domain=1)
    assert len(tasks) == 1 and tasks[0].domain == "retail"
    assert tasks[0].snapshot == str(root.resolve())
    assert seen == [root]
