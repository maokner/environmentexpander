"""Synthetic policies and fake original-tool objects; no model imports or network."""

import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from expander.retail_ptc import state_hash
from training.contract import (
    ARTIFACTS,
    VERSION,
    bundle_digest,
    require_training_evidence,
    validate_manifest,
    validate_splits,
)
from training.retail_adapter import RetailRollout
from training.sandbox import worker_command


class FakeTool:
    def __init__(self, name):
        self.name = name

    def invoke(self, data, **args):
        if self.name == "find_user_id_by_email":
            return json.dumps("customer")
        if self.name == "get_user_details":
            return json.dumps(data["users"][args["user_id"]])
        order = data["orders"][args["order_id"]]
        if self.name == "cancel_pending_order":
            order["status"] = "cancelled"
            order["cancel_reason"] = args["reason"]
            order["payment_history"].append({"transaction_type": "refund", "amount": 10.0})
        return json.dumps(order)


class RetailTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "policy.md").write_text("Authenticate, inspect, confirm before mutation.")
        (self.root / "tools.json").write_text("[]")
        data = {
            "users": {"customer": {"orders": ["#1"]}},
            "orders": {
                "#1": {
                    "user_id": "customer",
                    "status": "pending",
                    "payment_history": [{"transaction_type": "payment", "amount": 10.0}],
                }
            },
        }
        scenario = {
            "initial_hash": state_hash(data),
            "checkout": "fake-not-imported",
            "user_id": "customer",
            "email": "c@example.invalid",
            "request": "Cancel my pending orders; ordered by mistake.",
        }
        for name, content in (("initial", data), ("scenario", scenario)):
            (self.root / f"{name}.json").write_text(json.dumps(content))
        tools = {
            name: FakeTool(name)
            for name in (
                "find_user_id_by_email",
                "get_user_details",
                "get_order_details",
                "cancel_pending_order",
            )
        }
        mock = patch("expander.retail_ptc.upstream", return_value=SimpleNamespace(tools_map=tools))
        mock.start()
        self.addCleanup(mock.stop)

    def solve(self, mode):
        env = RetailRollout(self.root, mode)
        actions = [
            ("find_user_id_by_email", {"email": "c@example.invalid"}),
            ("get_order_details", {"order_id": "#1"}),
        ]
        for tool, args in actions:
            self.call(env, mode, tool, args)
        env.step(
            {"kind": "message", "order_ids": ["#1"], "message": "Confirm #1, ordered by mistake?"}
        )
        self.call(
            env, mode, "cancel_pending_order", {"order_id": "#1", "reason": "ordered by mistake"}
        )
        env.step({"kind": "finish", "order_ids": ["#1"], "refund_total": 10.0})
        return env

    def call(self, env, mode, tool, args):
        action = {"kind": "tool", "tool": tool, "arguments": args}
        if mode == "ptc":
            arguments = ", ".join(f"{key}={value!r}" for key, value in args.items())
            action = {"kind": "program", "code": f"v = {tool}({arguments})\nresult = {{'v': v}}"}
        return env.step(action)

    def test_direct_ptc_match_and_input_unchanged(self):
        before = (self.root / "initial.json").read_bytes()
        direct, ptc = self.solve("direct"), self.solve("ptc")
        self.assertEqual(direct.result()["reward"], 1)
        self.assertEqual(direct.result(), ptc.result())
        self.assertEqual(direct._episode.data, ptc._episode.data)
        self.assertEqual(before, (self.root / "initial.json").read_bytes())

    def test_reset_and_concurrent_instances_are_private(self):
        solved = self.solve("direct")
        other = RetailRollout(self.root, "direct")
        self.assertEqual(other._episode.data["orders"]["#1"]["status"], "pending")
        solved.reset()
        self.assertEqual(solved._episode.data, other._episode.data)
        with self.assertRaises(RuntimeError):
            solved.result()

    def test_checker_does_not_mutate_state(self):
        env = self.solve("direct")
        before = copy.deepcopy(env._episode.data)
        self.assertEqual(env.result(), env.result())
        from expander.retail_ptc import Decision

        env._episode.inspect_outcome(Decision(kind="finish"))
        self.assertEqual(before, env._episode.data)

    def test_fabricated_success_scores_zero(self):
        env = RetailRollout(self.root, "direct")
        env.step({"kind": "finish", "order_ids": ["#1"], "refund_total": 10})
        self.assertEqual(env.result()["reward"], 0)
        with self.assertRaises(RuntimeError):
            env.step({"kind": "finish"})

    def test_unauthorized_mutation_is_rejected(self):
        env = RetailRollout(self.root, "direct")
        result = self.call(
            env,
            "direct",
            "cancel_pending_order",
            {"order_id": "#1", "reason": "ordered by mistake"},
        )
        self.assertIn("Authenticate", result["observation"])
        self.assertEqual(env._episode.data, env._episode.initial)

    def test_invalid_actions_exhaust_turn_budget(self):
        env = RetailRollout(self.root, "direct")
        for _ in range(48):
            env.step({"kind": "invalid"})
        self.assertEqual(env.result()["termination"], "turn_limit")
        self.assertEqual(env.result()["reward"], 0)

    def test_interpreter_rejects_imports(self):
        env = RetailRollout(self.root, "ptc")
        result = env.step({"kind": "program", "code": "import os\nresult = {}"})
        self.assertIn("Unsupported statement", result["observation"]["error"])

    def test_wrong_interface_cannot_execute(self):
        env = RetailRollout(self.root, "direct")
        result = env.step({"kind": "program", "code": "result = {}"})
        self.assertIn("not available", result["observation"]["error"])

    def test_prompt_matches_recorded_runner(self):
        from expander.retail_ptc import episode_prompt

        for mode in ("direct", "ptc"):
            system = RetailRollout(self.root, mode).messages()[0]["content"]
            self.assertEqual(
                system.split("\nDECISION SCHEMA:\n")[0], episode_prompt(self.root, mode)
            )

    def test_observations_do_not_include_expected_answer(self):
        env = RetailRollout(self.root, "direct")
        messages = env.messages()
        self.assertNotIn("initial_hash", json.dumps(messages))
        self.assertNotIn("expected_refund", json.dumps(messages))
        messages.clear()
        self.assertTrue(env.messages())


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "artifact").write_bytes(b"synthetic")
        artifact = {"path": "artifact", "sha256": hashlib.sha256(b"synthetic").hexdigest()}
        self.row = {
            "schema_version": VERSION,
            "environment": "retail-ptc-v1",
            "task_id": "t1",
            "lineage_id": "family1",
            "generator_revision": "fake",
            "tool_revision": "fake",
            "verifier_revision": "fake",
            "split": "train",
            "seed": 1,
            "mode": "direct",
            "artifacts": {key: copy.deepcopy(artifact) for key in ARTIFACTS},
        }

    def test_hash_validation(self):
        validate_manifest(self.row, self.root)
        (self.root / "artifact").write_bytes(b"tampered")
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            validate_manifest(self.row, self.root)

    def test_path_traversal(self):
        self.row["artifacts"]["initial"]["path"] = "../outside"
        with self.assertRaisesRegex(ValueError, "escapes"):
            validate_manifest(self.row, self.root)

    def test_lineage_leakage(self):
        second = copy.deepcopy(self.row)
        second.update(task_id="t2", split="test")
        with self.assertRaisesRegex(ValueError, "leakage"):
            validate_splits([self.row, second])

    def test_identical_initial_state_leakage(self):
        second = copy.deepcopy(self.row)
        second.update(task_id="t2", lineage_id="family2", split="dev")
        with self.assertRaisesRegex(ValueError, "leakage"):
            validate_splits([self.row, second])

    def test_both_modes_in_one_split(self):
        second = copy.deepcopy(self.row)
        second["mode"] = "ptc"
        validate_splits([self.row, second])

    def test_unknown_version(self):
        self.row["schema_version"] = "v999"
        with self.assertRaises(ValueError):
            validate_manifest(self.row, self.root)

    def test_review_gate_and_replay_is_not_fresh_solver(self):
        with self.assertRaisesRegex(ValueError, "review"):
            require_training_evidence(self.row)
        digest = self.row["artifacts"]["initial"]["sha256"]
        self.row["review"] = {
            "status": "approved",
            "reviewer": "Matt",
            "initial_sha256": digest,
            "bundle_sha256": bundle_digest(self.row),
            "evidence_uri": "review/1",
        }
        self.row["fresh_solver_check"] = {
            "status": "passed",
            "initial_sha256": digest,
            "bundle_sha256": bundle_digest(self.row),
            "review_evidence_uri": "review/1",
            "kind": "known_solution_replay",
            "trace_uri": "trace/1",
        }
        with self.assertRaisesRegex(ValueError, "fresh solver"):
            require_training_evidence(self.row)
        self.row["fresh_solver_check"]["kind"] = "fresh_reference_model"
        require_training_evidence(self.row)
        self.row["review"]["initial_sha256"] = "changed"
        with self.assertRaisesRegex(ValueError, "review"):
            require_training_evidence(self.row)

    def test_policy_change_invalidates_approval_and_solver_evidence(self):
        digest = self.row["artifacts"]["initial"]["sha256"]
        bundle = bundle_digest(self.row)
        self.row["review"] = {
            "status": "approved",
            "reviewer": "Matt",
            "initial_sha256": digest,
            "bundle_sha256": bundle,
            "evidence_uri": "review/1",
        }
        self.row["fresh_solver_check"] = {
            "status": "passed",
            "initial_sha256": digest,
            "bundle_sha256": bundle,
            "review_evidence_uri": "review/1",
            "kind": "fresh_reference_model",
            "trace_uri": "trace/1",
        }
        require_training_evidence(self.row)
        self.row["artifacts"]["policy"]["sha256"] = "changed"
        with self.assertRaisesRegex(ValueError, "review"):
            require_training_evidence(self.row)
        self.row["review"]["bundle_sha256"] = bundle_digest(self.row)
        with self.assertRaisesRegex(ValueError, "fresh solver"):
            require_training_evidence(self.row)


class SandboxTests(unittest.TestCase):
    def test_restricted_command_has_no_host_mounts(self):
        command = worker_command("local/worker@sha256:" + "a" * 64, "ee-rollout-test")
        for flag in ("--network=none", "--read-only", "--cap-drop=ALL", "--pull=never"):
            self.assertIn(flag, command)
        self.assertNotIn("--privileged", command)
        self.assertNotIn("--mount", command)
        self.assertNotIn("--gpus", command)

    def test_reject_unpinned_image(self):
        with self.assertRaises(ValueError):
            worker_command("worker:latest", "ee-rollout-test")


if __name__ == "__main__":
    unittest.main()
