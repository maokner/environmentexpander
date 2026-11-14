"""Fixed, CPU-only demonstrations of the actual adapter and integrity helpers."""

import copy
from pathlib import Path

from expander.ptc.program import execute
from expander.retail_ptc import state_hash
from training.contract import VERSION, bundle_digest, require_training_evidence, validate_splits
from training.retail_adapter import RetailRollout
from training.sandbox import worker_command


def rollout(root, mode="ptc", control="success"):
    """Execute scripted actions on the older retail scenario, with original tools.

    These are protocol demonstrations, not model-generated attempts or tests of
    the newly generated environments. Every call creates fresh private state.
    """
    env = RetailRollout(root, mode)
    episode = env._episode
    before = state_hash(episode.data)
    original_bytes = (Path(root) / "initial.json").read_bytes()

    def call(tool, arguments):
        action = {"kind": "tool", "tool": tool, "arguments": arguments}
        if mode == "ptc":
            args = ", ".join(f"{key}={value!r}" for key, value in arguments.items())
            action = {"kind": "program", "code": f"v={tool}({args})\nresult={{'v':v}}"}
        observation = env.step(action)["observation"]
        return observation["v"] if mode == "ptc" else observation

    if control == "forged":
        env.step(
            {
                "kind": "finish",
                "order_ids": sorted(episode.pending),
                "refund_total": episode.refund_cents / 100,
            }
        )
    elif control == "unauthorized":
        call(
            "cancel_pending_order",
            {"order_id": min(episode.pending), "reason": "ordered by mistake"},
        )
        env.step({"kind": "finish"})
    elif control == "success":
        if mode == "ptc":
            discovery = (
                f"uid=find_user_id_by_email(email={episode.scenario['email']!r})\n"
                "customer=get_user_details(user_id=uid)\nids=[]\ntotal=0\n"
                "for oid in customer['orders']:\n"
                "    order=get_order_details(order_id=oid)\n"
                "    if order['status']=='pending':\n"
                "        ids.append(oid)\n"
                "        for payment in order['payment_history']:\n"
                "            if payment['transaction_type']=='payment':\n"
                "                total += payment['amount']\n"
                "result={'ids':ids,'total':round(total,2)}"
            )
            found = env.step({"kind": "program", "code": discovery})["observation"]
            ids, total = found["ids"], found["total"]
        else:
            uid = call("find_user_id_by_email", {"email": episode.scenario["email"]})
            customer = call("get_user_details", {"user_id": uid})
            ids, total = [], 0
            for oid in customer["orders"]:
                order = call("get_order_details", {"order_id": oid})
                if order["status"] == "pending":
                    ids.append(oid)
                    total += sum(
                        p["amount"]
                        for p in order["payment_history"]
                        if p["transaction_type"] == "payment"
                    )
            total = round(total, 2)
        env.step(
            {
                "kind": "message",
                "message": "Confirm cancellation of " + ", ".join(ids) + " for ordered by mistake?",
                "order_ids": ids,
            }
        )
        if mode == "ptc":
            env.step(
                {
                    "kind": "program",
                    "code": f"ids={ids!r}\n"
                    "for oid in ids:\n"
                    "    order=cancel_pending_order(order_id=oid,reason='ordered by mistake')\n"
                    "result={'cancelled':ids}",
                }
            )
        else:
            for oid in ids:
                call("cancel_pending_order", {"order_id": oid, "reason": "ordered by mistake"})
        env.step({"kind": "finish", "order_ids": ids, "refund_total": total})
    else:
        raise ValueError("Unknown scripted control")
    result = env.result()
    final = state_hash(episode.data)
    env.reset()
    return {
        "mode": mode,
        "control": control,
        "result": result,
        "initial_hash": before,
        "final_hash": final,
        "reset_restores_initial": state_hash(env._episode.data) == before,
        "input_file_unchanged": (Path(root) / "initial.json").read_bytes() == original_bytes,
        "transcript": copy.deepcopy(episode.transcript),
        "changes": [
            {"id": key, "before": row["status"], "after": episode.data["orders"][key]["status"]}
            for key, row in episode.initial["orders"].items()
            if episode.data["orders"][key] != row
        ],
        "provenance": "Scripted local protocol check, real original tools, no model calls. Older derived tau-bench scenario.",
    }


def admission(control):
    """Run real contract checks against a clearly synthetic metadata fixture."""
    artifact = {"path": "fixture.json", "sha256": "a" * 64}
    row = {
        "schema_version": VERSION,
        "environment": "retail-ptc-v1",
        "task_id": "demo-task",
        "lineage_id": "demo-family",
        "split": "train",
        "seed": 1,
        "mode": "direct",
        "generator_revision": "demo",
        "tool_revision": "demo",
        "verifier_revision": "demo",
        "artifacts": {
            key: copy.deepcopy(artifact)
            for key in ("initial", "scenario", "tools", "policy", "verifier")
        },
    }
    digest = bundle_digest(row)
    if control in {"replay", "changed_policy"}:
        row["review"] = {
            "status": "approved",
            "reviewer": "Matt",
            "initial_sha256": "a" * 64,
            "bundle_sha256": digest,
            "evidence_uri": "synthetic-demo-only",
        }
        row["fresh_solver_check"] = {
            "status": "passed",
            "initial_sha256": "a" * 64,
            "bundle_sha256": digest,
            "review_evidence_uri": "synthetic-demo-only",
            "kind": "known_solution_replay" if control == "replay" else "fresh_reference_model",
            "trace_uri": "synthetic-demo-only",
        }
    if control == "changed_policy":
        row["artifacts"]["policy"]["sha256"] = "b" * 64
    try:
        if control in {"leakage", "paired_modes"}:
            second = copy.deepcopy(row)
            second.update(mode="ptc", split="test" if control == "leakage" else "train")
            validate_splits([row, second])
        elif control in {"unreviewed", "replay", "changed_policy"}:
            require_training_evidence(row)
        else:
            raise ValueError("Unknown control")
    except ValueError as exc:
        return {
            "accepted": False,
            "reason": str(exc),
            "fixture": "synthetic metadata only; no actual approval or solver evidence",
        }
    return {
        "accepted": True,
        "reason": "Paired direct/PTC modes remain in one split.",
        "fixture": "synthetic metadata only; this is a split check, not training approval",
    }


PROGRAMS = {
    "valid": "rows=[{'amount':4},{'amount':6}]\ntotal=0\nfor row in rows:\n    total += row['amount']\nresult={'total':total}",
    "import": "import os\nresult={}",
    "loop": "while True:\n    x=1\nresult={}",
    "method": "items=[]\nitems.extend([1])\nresult={}",
    "budget": "for x in [1,2,3]:\n    for y in [1,2,3]:\n        z=1\nresult={}",
}


def interpreter(control):
    class NoTools:
        def call(self, name, arguments):
            raise ValueError("No tools exposed in this fixed interpreter demonstration")

    code = PROGRAMS[control]
    try:
        result = execute(
            code, NoTools(), extended=True, max_iterations=5 if control == "budget" else 200
        )
    except (ValueError, TypeError, KeyError) as exc:
        return {"blocked": True, "reason": str(exc), "code": code}
    return {"blocked": False, "result": result, "code": code}


def sandbox_profile():
    command = worker_command("local/episode-worker@sha256:" + "a" * 64, "ee-rollout-demo")
    return {
        "argv": command,
        "launched": False,
        "note": "Real command-builder output with an illustrative digest. Worker image and supervisor are not implemented; this command was not launched.",
    }
