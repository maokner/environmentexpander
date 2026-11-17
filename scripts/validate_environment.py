"""Mechanical tool/lifecycle checks, without solvers, benchmark scoring, or ML."""

import argparse
import copy
import json
from decimal import Decimal
from pathlib import Path

from expander.environment import Tau2Environment
from expander.snapshots import file_hash, load_snapshot
from expander.tau_expansion import save


def cents(value):
    return int((Decimal(str(value)) * 100).quantize(Decimal(1)))


def invoke(env, name, arguments):
    if env.mode == "direct":
        reply = env.step({"kind": "tool", "tool": name, "arguments": arguments})
        return reply["observation"]
    args = ", ".join(f"{key}={value!r}" for key, value in arguments.items())
    reply = env.step({"kind": "program", "code": f"v = {name}({args})\nresult = {{'value': v}}"})
    return reply["observation"]["value"]


def probe(bundle, checkout, python, output):
    snapshot = load_snapshot(bundle, checkout)
    original = json.loads(
        (Path(checkout) / "data/tau2/domains" / snapshot.domain / "db.json").read_text()
    )
    linked = "orders" if snapshot.domain == "retail" else "reservations"
    candidates = {
        key: row for key, row in snapshot.state[linked].items() if key not in original[linked]
    }
    key, row = next(
        (key, row)
        for key, row in candidates.items()
        if row["status"] == ("pending" if snapshot.domain == "retail" else None)
    )
    uid = row["user_id"]
    before_file = file_hash(Path(bundle) / "expanded.json")
    with (
        Tau2Environment(bundle, checkout, python=python) as direct,
        Tau2Environment(bundle, checkout, python=python, mode="ptc") as ptc,
    ):
        public = direct.reset(
            "Scripted tool compatibility probe, not a benchmark conversation.", seed=7
        )
        ptc.reset("Scripted tool compatibility probe, not a benchmark conversation.", seed=7)
        assert "state" not in public and "state_hash" not in public
        initial = direct.export_state()
        assert initial == ptc.export_state()
        finals, receipts = [], []
        for env in (direct, ptc):
            if snapshot.domain == "retail":
                email = snapshot.state["users"][uid]["email"]
                assert invoke(env, "find_user_id_by_email", {"email": email}) == uid
                read, cancel, arguments = (
                    "get_order_details",
                    "cancel_pending_order",
                    {"order_id": key, "reason": "no longer needed"},
                )
            else:
                read, cancel, arguments = (
                    "get_reservation_details",
                    "cancel_reservation",
                    {"reservation_id": key},
                )
                assert invoke(env, "get_user_details", {"user_id": uid})["user_id"] == uid
            assert (
                invoke(env, read, {"order_id" if linked == "orders" else "reservation_id": key})[
                    "status"
                ]
                == initial[linked][key]["status"]
            )
            changed = invoke(env, cancel, arguments)
            assert changed["status"] == "cancelled"
            final = env.export_state()
            assert final[linked][key]["status"] == "cancelled"
            for table, records in initial.items():
                for record_id, record in records.items():
                    if table != linked or record_id != key:
                        assert final[table][record_id] == record
            history = final[linked][key]["payment_history"]
            if linked == "orders":
                paid = sum(
                    cents(p["amount"]) for p in history if p["transaction_type"] == "payment"
                )
                refunds = sum(
                    cents(p["amount"]) for p in history if p["transaction_type"] == "refund"
                )
                assert paid == refunds
            else:
                assert sum(cents(p["amount"]) for p in history) == 0
            if env is direct:
                assert ptc.export_state() == initial
            before_error = copy.deepcopy(final)
            bad_argument = invoke(env, "get_user_details", {"user_id": 42})
            assert "error" in bad_argument
            assert env.export_state() == before_error
            invalid = invoke(env, "unknown_tool", {})
            assert "error" in invalid
            assert env.export_state() == before_error
            env.step({"kind": "finish", "answer": "Mechanical compatibility probe completed."})
            receipt = env.result()
            assert receipt["reward"] is None and receipt["evaluation"] == "not_configured"
            assert receipt["tool_errors"] == 2
            receipts.append(receipt)
            finals.append(final)
        assert finals[0] == finals[1]
        direct.reset("Reset probe", seed=7)
        assert direct.export_state() == initial
    assert before_file == file_hash(Path(bundle) / "expanded.json")
    result = {
        "passed": True,
        "kind": "scripted_mechanical_tool_probe",
        "domain": snapshot.domain,
        "state_reset": True,
        "private_instances": True,
        "direct_ptc_final_states_equal": True,
        "source_snapshot_unchanged": True,
        "refund_accounting": True,
        "unknown_tool_nonmutating": True,
        "malformed_arguments_nonmutating": True,
        "solver_run": False,
        "benchmark_score": None,
        "policy_conversation_evaluated": False,
        "runtime_receipts": receipts,
        "snapshot_manifest_hash": snapshot.manifest_hash,
    }
    save(output, result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshots", type=Path, required=True)
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--python", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    for domain in ("retail", "airline"):
        result = probe(
            args.snapshots / domain, args.checkout, args.python, args.output / f"{domain}.json"
        )
        print(
            f"{domain}: mechanical tool/reset/isolation checks passed; no benchmark score",
            flush=True,
        )
        assert result["passed"]


if __name__ == "__main__":
    main()
