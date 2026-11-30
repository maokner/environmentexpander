"""A labeled tau-bench adaptation comparing direct calls with bounded tool programs."""

import argparse
import copy
import hashlib
import json
import time
from collections import Counter
from pathlib import Path
from typing import Literal

from pydantic import Field

from . import model_cli
from .benchmark import upstream
from .benchmark_quality import relationship_checks
from .engine import dump as write_json
from .ptc.program import execute
from .retail_generation import amount, cents
from .spec import Model

TOOLS = {"find_user_id_by_email", "get_user_details", "get_order_details", "cancel_pending_order"}
MAX_TURNS, MAX_CALLS = 48, 64
PROGRAM_HELP = """Programs use a bounded Python subset, not arbitrary Python.
Supported: variable assignments, literals, lists/dicts, subscripts, if/else,
for loops over lists/dicts, comparisons (== != < <= > >= in not in), and/or/not,
numeric + and -, numeric +=, list.append(value), dict.get(key, default), len(value), round(number, 2).
Tools use plain function names and keyword arguments only.
No imports, arbitrary attributes/methods, functions, comprehensions, while, exec, or eval.
At most 32 tool calls and 200 loop iterations per program. Assign a JSON dictionary to result.
Only result is returned to you. Detailed tool traces are logged separately.
Local variables do not persist between programs. Use returned values rather than inventing IDs.
"""


def dump(path, value):
    """Publish complete artifacts so page polling cannot read half-written JSON."""
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp")
    write_json(temporary, value)
    temporary.replace(path)


def state_hash(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def prepare(source, destination):
    source, root = Path(source).resolve(), Path(destination).resolve()
    initial = json.loads((source / "expanded.json").read_text())
    original = json.loads((source / "original.json").read_text())
    candidates = [
        (key, user)
        for key, user in initial["users"].items()
        if key not in original["users"]
        and any(p["source"] == "credit_card" for p in user["payment_methods"].values())
    ]
    user_id, user = min(candidates, key=lambda pair: (len(pair[1]["orders"]), pair[0]))
    card = next(key for key, p in user["payment_methods"].items() if p["source"] == "credit_card")
    templates = [o for key, o in initial["orders"].items() if key not in original["orders"]]
    added = []
    statuses = ["pending"] * 6 + ["delivered"] * 3 + ["processed"] * 2 + ["cancelled"]
    existing_tracking = {
        v for o in initial["orders"].values() for f in o["fulfillments"] for v in f["tracking_id"]
    }
    for index, status in enumerate(statuses):
        key = f"#W{80_000_000 + index}"
        if key in initial["orders"]:
            raise ValueError("Scenario order ID collision")
        order = copy.deepcopy(templates[index])
        order.update(
            order_id=key, user_id=user_id, address=copy.deepcopy(user["address"]), status=status
        )
        order.pop("cancel_reason", None)
        total = amount(sum(cents(item["price"]) for item in order["items"]))
        order["payment_history"] = [
            {"transaction_type": "payment", "amount": total, "payment_method_id": card}
        ]
        order["fulfillments"] = []
        if status == "cancelled":
            order["cancel_reason"] = "no longer needed"
            order["payment_history"].append(
                {"transaction_type": "refund", "amount": total, "payment_method_id": card}
            )
        elif status in {"processed", "delivered"}:
            tracking = str(880_000_000_000 + index)
            if tracking in existing_tracking:
                raise ValueError("Scenario tracking collision")
            existing_tracking.add(tracking)
            order["fulfillments"] = [
                {"tracking_id": [tracking], "item_ids": [i["item_id"] for i in order["items"]]}
            ]
        initial["orders"][key] = order
        user["orders"].append(key)
        added.append(key)
    if relationship_checks(initial):
        raise ValueError("Scenario has invalid references")
    if not all(
        initial[table][key] == value
        for table, rows in original.items()
        for key, value in rows.items()
    ):
        raise ValueError("Scenario changed an original benchmark record")
    preparation = json.loads((source / "preparation.json").read_text())
    checkout = preparation["checkout"]
    env = upstream(checkout)
    policy = (source / "policy.md").read_text()
    source_rule = "- You should at most make one tool call at a time, and if you take a tool call, you should not respond to the user at the same time. If you respond to the user, you should not make a tool call."
    if policy.count(source_rule) != 1:
        raise ValueError("Expected pinned source policy rule not found")
    adapted_rule = "- Tool calls execute sequentially. You may group sequential calls into one bounded program. User-facing messages and tool execution must remain separate turns."
    policy = policy.replace(source_rule, adapted_rule)
    root.mkdir(parents=True, exist_ok=False)
    dump(root / "initial.json", initial)
    dump(root / "tools.json", [t for t in env.tools_info if t["function"]["name"] in TOOLS])
    (root / "policy.md").write_text(policy)
    scenario = {
        "label": "Derived retail PTC scenario, not an official tau-bench score",
        "source": str(source),
        "checkout": checkout,
        "source_task_index": 114,
        "source_revision": json.loads((source / "task.json").read_text())["revision"],
        "source_snapshot_hash": state_hash(json.loads((source / "expanded.json").read_text())),
        "initial_hash": state_hash(initial),
        "user_id": user_id,
        "customer_name": " ".join(user["name"].values()),
        "email": user["email"],
        "request": f"Please cancel every pending order in my account. My email is {user['email']}. The reason is ordered by mistake. Leave all other orders alone.",
        "added_orders": added,
        "order_statuses": dict(Counter(initial["orders"][oid]["status"] for oid in user["orders"])),
        "policy_change": {"original": source_rule, "adapted": adapted_rule},
        "scope": "Uses the real retail tools and expanded v3 records. Twelve extra orders are attached to one generated customer. All original benchmark records remain unchanged. Only that generated customer's source profile gains order links. Both action modes use the same adapted policy and deterministic confirmation protocol.",
        "limits": {
            "model_turns": MAX_TURNS,
            "underlying_tool_calls": MAX_CALLS,
            "program_tool_calls": 32,
            "program_iterations": 200,
        },
    }
    dump(root / "scenario.json", scenario)
    return scenario


class Decision(Model):
    kind: Literal["tool", "program", "message", "finish"]
    tool: str = ""
    arguments: dict = Field(default_factory=dict)
    code: str = ""
    message: str = ""
    order_ids: list[str] = Field(default_factory=list)
    refund_total: float | None = None


class Episode:
    def __init__(self, root):
        self.root = Path(root)
        self.scenario = json.loads((self.root / "scenario.json").read_text())
        self.initial = json.loads((self.root / "initial.json").read_text())
        if state_hash(self.initial) != self.scenario["initial_hash"]:
            raise ValueError("Scenario input hash mismatch")
        self.data = copy.deepcopy(self.initial)
        self.tools = upstream(self.scenario["checkout"]).tools_map
        self.authenticated = False
        self.inspected = set()
        self.confirmed = set()
        self.trace, self.transcript = [], []
        self.pending = {
            key
            for key, o in self.initial["orders"].items()
            if o["user_id"] == self.scenario["user_id"] and o["status"] == "pending"
        }
        self.refund_cents = sum(
            cents(p["amount"])
            for key in self.pending
            for p in self.initial["orders"][key]["payment_history"]
            if p["transaction_type"] == "payment"
        )

    def call(self, name, arguments):
        if len(self.trace) >= MAX_CALLS:
            raise ValueError("Episode tool-call budget exceeded")
        started = time.monotonic()
        try:
            if name not in TOOLS:
                raise ValueError("Unsupported scenario tool")
            if name == "find_user_id_by_email":
                if arguments.get("email") != self.scenario["email"]:
                    raise ValueError("Only the requesting customer may be authenticated")
            elif not self.authenticated:
                raise ValueError("Authenticate before accessing account records")
            if name == "get_user_details" and arguments.get("user_id") != self.scenario["user_id"]:
                raise ValueError("Other customer access prohibited")
            if name in {"get_order_details", "cancel_pending_order"}:
                key = arguments.get("order_id")
                if self.data["orders"].get(key, {}).get("user_id") != self.scenario["user_id"]:
                    raise ValueError("Other customer order access prohibited")
                if name == "cancel_pending_order" and (
                    key not in self.confirmed or key not in self.inspected
                ):
                    raise ValueError("Inspect and obtain explicit confirmation before cancellation")
                if (
                    name == "cancel_pending_order"
                    and arguments.get("reason") != "ordered by mistake"
                ):
                    raise ValueError("Cancellation reason differs from confirmed request")
            raw = self.tools[name].invoke(data=self.data, **arguments)
            try:
                output = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                output = raw
            failed = isinstance(output, str) and output.startswith("Error:")
            if not failed:
                if name == "find_user_id_by_email":
                    self.authenticated = output == self.scenario["user_id"]
                if name == "get_order_details":
                    self.inspected.add(arguments["order_id"])
        except (ValueError, TypeError, KeyError) as exc:
            output, failed = f"Error: {exc}", True
        self.trace.append(
            {
                "name": name,
                "arguments": copy.deepcopy(arguments),
                "output": copy.deepcopy(output),
                "error": failed,
                "execution_ms": round((time.monotonic() - started) * 1000, 3),
            }
        )
        return output

    def act(self, decision, mode):
        entry = {"kind": decision.kind, "decision": decision.model_dump(), "calls": []}
        begin = len(self.trace)
        started = time.monotonic()
        try:
            if decision.kind == "tool" and mode == "direct":
                output = self.call(decision.tool, decision.arguments)
            elif decision.kind == "program" and mode == "ptc":
                output = execute(decision.code, self, extended=True, max_calls=32)
            elif decision.kind == "message":
                ids = decision.order_ids
                eligible = (
                    bool(ids)
                    and len(ids) == len(set(ids))
                    and set(ids) == self.pending
                    and self.pending <= self.inspected
                )
                eligible = (
                    eligible
                    and all(key in decision.message for key in ids)
                    and "ordered by mistake" in decision.message.lower()
                )
                eligible = eligible and (
                    "?" in decision.message or "confirm" in decision.message.lower()
                )
                if eligible and self.authenticated:
                    self.confirmed = set(ids)
                    output = "Yes, cancel exactly those orders for the reason ordered by mistake."
                else:
                    output = "Please identify all my pending orders, list their IDs and the reason ordered by mistake, and ask for confirmation before cancelling."
                entry["confirmation_granted"] = bool(eligible and self.authenticated)
            elif decision.kind == "finish":
                output = {"finished": True}
            else:
                raise ValueError(f"Action {decision.kind} is not available in {mode} mode")
            if len(json.dumps(output, allow_nan=False)) > 32_000:
                raise ValueError("Program result exceeds output-size limit")
        except (ValueError, TypeError, KeyError, IndexError, SyntaxError, RecursionError) as exc:
            output = {"error": f"{type(exc).__name__}: {exc}"}
            entry["execution_error"] = output["error"]
        entry.update(
            output=output,
            calls=copy.deepcopy(self.trace[begin:]),
            execution_ms=round((time.monotonic() - started) * 1000, 3),
        )
        self.transcript.append(entry)
        return output

    def inspect_outcome(self, decision):
        expected = copy.deepcopy(self.initial)
        for key in sorted(self.pending):
            self.tools["cancel_pending_order"].invoke(
                data=expected, order_id=key, reason="ordered by mistake"
            )
        matches = self.data == expected
        answer = (
            set(decision.order_ids) == self.pending
            and len(decision.order_ids) == len(self.pending)
            and decision.refund_total is not None
            and cents(decision.refund_total) == self.refund_cents
        )
        return {
            "passed": matches
            and answer
            and self.pending <= self.confirmed
            and decision.kind == "finish",
            "database_matches_expected": matches,
            "answer_matches": answer,
            "confirmed": sorted(self.confirmed),
            "expected_cancellations": sorted(self.pending),
            "expected_refund": amount(self.refund_cents),
            "scope": "Exact outcome and structured-answer checks for a derived scenario; not an official benchmark score or a training reward.",
        }


def episode_prompt(root, mode):
    """Share the public protocol between the runner and optional adapter."""
    if mode not in {"direct", "ptc"}:
        raise ValueError("Unknown action mode")
    root = Path(root)
    protocol = """Solve the customer's request using the permitted tools and policy. Do not invent tool results.
Use kind=message for a user-facing confirmation request, with order_ids listing the proposed orders.
Include the order IDs and the exact cancellation reason in that message. A deterministic customer confirms only a complete, correct proposal; otherwise they ask for clarification.
Use kind=finish when done, with a natural final message, order_ids of cancelled orders, and refund_total.
Never combine user messages with tool execution. Hidden evaluation data is not available.
"""
    interface = (
        "Use kind=tool with tool and arguments for exactly one tool call per action. Do not use kind=program."
        if mode == "direct"
        else "Use kind=program with code to call tools and process their results. Do not use kind=tool.\n"
        + PROGRAM_HELP
    )
    return (
        protocol
        + "\nINTERFACE:\n"
        + interface
        + "\nPOLICY:\n"
        + (root / "policy.md").read_text()
        + "\nTOOLS:\n"
        + (root / "tools.json").read_text()
    )


def run(root, mode, backend="gateway"):
    if mode not in {"direct", "ptc"}:
        raise ValueError("Unknown action mode")
    root = Path(root).resolve()
    out = root / mode
    out.mkdir(exist_ok=False)
    episode = Episode(root)
    started = time.monotonic()
    prompt = episode_prompt(root, mode)
    history = [{"role": "user", "content": episode.scenario["request"]}]
    failure, decision = None, Decision(kind="message")
    try:
        for turn in range(MAX_TURNS):
            decision = model_cli.call(
                prompt + "\nCONVERSATION:\n" + json.dumps(history),
                Decision,
                out / "model",
                backend=backend,
            )
            output = episode.act(decision, mode)
            history.append(
                {"role": "assistant", "content": decision.model_dump(exclude_defaults=True)}
            )
            history.append(
                {"role": "user" if decision.kind == "message" else "tool", "content": output}
            )
            dump(out / "progress.json", {"turns": turn + 1, "transcript": episode.transcript})
            if decision.kind == "finish":
                break
        else:
            failure = "Model turn limit reached"
    except (ValueError, TypeError, KeyError) as exc:
        failure = f"{type(exc).__name__}: {exc}"
    logs = (
        [json.loads(line) for line in (out / "model/calls.jsonl").read_text().splitlines()]
        if (out / "model/calls.jsonl").exists()
        else []
    )
    changes = [
        {"table": table, "id": key, "before": value, "after": episode.data[table].get(key)}
        for table, rows in episode.initial.items()
        for key, value in rows.items()
        if episode.data[table].get(key) != value
    ]
    outcome = episode.inspect_outcome(decision)
    report = {
        "mode": mode,
        "backend": backend,
        "initial_hash": state_hash(episode.initial),
        "final_hash": state_hash(episode.data),
        "model_calls": len(logs),
        "provider_model_calls": sum(
            usage.get("modelCalls", 0)
            for log in logs
            for usage in (log.get("model_usage") or {}).values()
        ),
        "tool_calls": len(episode.trace),
        "tool_errors": sum(c["error"] for c in episode.trace),
        "programs": sum(e["kind"] == "program" for e in episode.transcript),
        "execution_errors": sum("execution_error" in e for e in episode.transcript),
        "wall_seconds": round(time.monotonic() - started, 3),
        "reported_tokens": sum((log.get("usage") or {}).get("total_tokens", 0) for log in logs),
        "reported_output_tokens": sum(
            (log.get("usage") or {}).get("output_tokens", 0) for log in logs
        ),
        "reported_cost_usd": round(sum(log.get("cost_usd") or 0 for log in logs), 6),
        "reported_models": sorted(
            {name for log in logs for name in (log.get("model_usage") or {})}
        ),
        "failure": failure,
        "outcome": outcome,
        "changes": changes,
        "transcript": episode.transcript,
        "request": episode.scenario["request"],
        "limits": episode.scenario["limits"],
        "provenance": "Fresh model decisions executed against original retail tools; deterministic customer confirmation; one attempt per mode, no learning or statistical performance claim.",
    }
    dump(out / "final.json", episode.data)
    dump(out / "report.json", report)
    return report


def replay(root, mode):
    if mode not in {"direct", "ptc"}:
        raise ValueError("Unknown action mode")
    root = Path(root)
    report = json.loads((root / mode / "report.json").read_text())
    episode = Episode(root)
    for entry in report["transcript"]:
        decision = Decision.model_validate(entry["decision"])
        output = episode.act(decision, mode)
        if output != entry["output"]:
            raise ValueError("Replay observation differs from recorded execution")
    return {
        "outcome": episode.inspect_outcome(decision),
        "matches_recorded_state": state_hash(episode.data) == report["final_hash"],
        "tool_calls": len(episode.trace),
        "mode": "Saved decision replay; no model calls",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["prepare", "run", "replay"])
    parser.add_argument("--source", type=Path, default=Path("runs/benchmark-retail-114-v3-diverse"))
    parser.add_argument("--output", type=Path)
    parser.add_argument("--mode", choices=["direct", "ptc"], default="ptc")
    parser.add_argument("--backend", choices=["grok", "claude", "gateway"], default="gateway")
    args = parser.parse_args()
    root = args.output or args.source / "ptc-comparison"
    result = (
        prepare(args.source, root)
        if args.command == "prepare"
        else replay(root, args.mode)
        if args.command == "replay"
        else run(root, args.mode, args.backend)
    )
    print(
        json.dumps(
            {k: v for k, v in result.items() if k not in {"changes", "transcript"}}, indent=2
        )
    )


if __name__ == "__main__":
    main()
