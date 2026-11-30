"""A pinned tau-bench retail case using upstream tools, user prompt, and reward code."""

import argparse
import copy
import hashlib
import json
import sqlite3
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Literal

from . import model_cli
from .benchmark_quality import quality_report
from .database import connect, inspect
from .engine import build, dump
from .ptc.program import execute
from .recipe import starter
from .retail_generation import cents, generate_retail
from .spec import Generator, Model

PIN = "59a200c6d575d595120f1cb70fea53cef0632f6b"
TASK_INDEX = 114


def upstream(path):
    path = Path(path).resolve()
    revision = subprocess.check_output(
        ["git", "-C", str(path), "rev-parse", "HEAD"], text=True
    ).strip()
    if revision != PIN:
        raise ValueError(f"Expected pinned tau-bench revision {PIN}, got {revision}")
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
    from tau_bench.envs.retail.env import MockRetailDomainEnv

    return MockRetailDomainEnv(user_strategy="human", task_index=TASK_INDEX)


def data_metrics(data):
    orders, users = data["orders"], data["users"]
    return {
        "counts": {table: len(rows) for table, rows in data.items()},
        "total_records": sum(map(len, data.values())),
        "order_statuses": dict(Counter(o["status"] for o in orders.values())),
        "orphan_order_users": sum(o["user_id"] not in users for o in orders.values()),
        "missing_user_order_links": sum(
            key not in users.get(o["user_id"], {}).get("orders", []) for key, o in orders.items()
        ),
        "missing_products": sum(
            item["product_id"] not in data["products"]
            for o in orders.values()
            for item in o["items"]
        ),
    }


def probe_tools(env, original, expanded):
    """Exercise original tool behavior on every new order in isolated records."""
    checks, failures, skipped = Counter(), [], Counter()
    for key, order in expanded["orders"].items():
        if key in original["orders"]:
            continue
        user_id = order["user_id"]

        def state(key=key, order=order, user_id=user_id):
            return {
                "orders": {key: copy.deepcopy(order)},
                "users": {user_id: copy.deepcopy(expanded["users"][user_id])},
                "products": expanded["products"],
            }

        if order["status"] == "delivered":
            data = state()
            payment_id = order["payment_history"][0]["payment_method_id"]
            raw = env.tools_map["return_delivered_order_items"].invoke(
                data,
                order_id=key,
                item_ids=[i["item_id"] for i in order["items"]],
                payment_method_id=payment_id,
            )
            checks["return_delivered"] += 1
            if raw.startswith("Error:") or data["orders"][key]["status"] != "return requested":
                failures.append({"order": key, "probe": "return", "output": raw})
            payment = expanded["users"][user_id]["payment_methods"][payment_id]
            alternatives = [
                (item, variant)
                for item in order["items"]
                for variant in expanded["products"][item["product_id"]]["variants"].values()
                if variant["available"]
                and variant["item_id"] != item["item_id"]
                and (
                    payment["source"] != "gift_card"
                    or payment["balance"] >= round(variant["price"] - item["price"], 2)
                )
            ]
            if alternatives:
                item, variant = alternatives[0]
                data = state()
                raw = env.tools_map["exchange_delivered_order_items"].invoke(
                    data,
                    order_id=key,
                    item_ids=[item["item_id"]],
                    new_item_ids=[variant["item_id"]],
                    payment_method_id=payment_id,
                )
                checks["exchange_delivered"] += 1
                if (
                    raw.startswith("Error:")
                    or data["orders"][key]["status"] != "exchange requested"
                ):
                    failures.append({"order": key, "probe": "exchange", "output": raw})
            else:
                skipped["no_affordable_available_exchange"] += 1
        else:
            data = state()
            raw = env.tools_map["cancel_pending_order"].invoke(
                data, order_id=key, reason="ordered by mistake"
            )
            if order["status"] == "pending":
                checks["cancel_pending"] += 1
                if raw.startswith("Error:") or data["orders"][key]["status"] != "cancelled":
                    failures.append({"order": key, "probe": "cancel", "output": raw})
                else:
                    expected_refunds = [
                        {**p, "transaction_type": "refund"} for p in order["payment_history"]
                    ]
                    actual_refunds = data["orders"][key]["payment_history"][
                        len(order["payment_history"]) :
                    ]
                    if actual_refunds != expected_refunds:
                        failures.append({"order": key, "probe": "cancel refund", "output": raw})
                    for payment in order["payment_history"]:
                        payment_id = payment["payment_method_id"]
                        source = expanded["users"][user_id]["payment_methods"][payment_id]
                        if source["source"] == "gift_card" and cents(
                            data["users"][user_id]["payment_methods"][payment_id]["balance"]
                        ) != cents(source["balance"]) + cents(payment["amount"]):
                            failures.append(
                                {"order": key, "probe": "gift card refund", "output": raw}
                            )
            else:
                checks["reject_nonpending_cancellation"] += 1
                if not raw.startswith("Error:") or data != state():
                    failures.append({"order": key, "probe": "reject cancellation", "output": raw})
    return {
        "checks": dict(checks),
        "total": sum(checks.values()),
        "failures": failures,
        "skipped": dict(skipped),
        "scope": "Deterministic original-tool probes on generated orders; not independent agent rollouts or additional benchmark tasks.",
    }


def prepare(checkout, destination, seed=0):
    root = Path(destination).resolve()
    root.mkdir(parents=True, exist_ok=False)
    env = upstream(checkout)
    original = copy.deepcopy(env.data)
    source = root / "source"
    source.mkdir()
    with sqlite3.connect(source / "seed.sqlite") as db:
        for table, rows in original.items():
            db.execute(f'CREATE TABLE "{table}" (id TEXT PRIMARY KEY, payload TEXT NOT NULL)')
            db.executemany(
                f'INSERT INTO "{table}" VALUES (?,?)',
                [(key, json.dumps(value)) for key, value in rows.items()],
            )
    (source / "docs.md").write_text(
        "Tau-bench JSON records imported as keyed SQLite payloads. Only users are expanded; linked order initialization is a domain-specific export step.\n"
    )
    dump(source / "tools.json", env.tools_info)
    recipe = starter(inspect(source / "seed.sqlite"))
    recipe.seed = seed
    for entity in recipe.entities:
        if entity.table == "users":
            entity.target_count = 1000
            entity.generators["id"] = Generator(kind="sequence", prefix="expanded-user-")
    dump(source / "recipe.json", recipe.model_dump())
    built = build(source, recipe, root / "expansion", allow_model=False)
    expanded = copy.deepcopy(original)
    database = root / "expansion" / built["id"] / "clean.sqlite"
    with connect(database, True) as db:
        generated = [
            (row["id"], json.loads(row["payload"]))
            for row in db.execute("SELECT * FROM users")
            if row["id"] not in original["users"]
        ]
    expanded, generation = generate_retail(original, [key for key, _ in generated], seed=seed)
    generation["behavior_probes"] = probe_tools(env, original, expanded)
    if generation["behavior_probes"]["failures"]:
        raise ValueError("Generated records fail original-tool behavior probes")
    generation["generator_source_hashes"] = {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (
            Path(__file__),
            Path(__file__).with_name("retail_generation.py"),
            Path(__file__).with_name("benchmark_quality.py"),
            Path(__file__).with_name("retail_identity.py"),
        )
    }
    dump(root / "generation.json", generation)
    dump(root / "quality.json", quality_report(original, expanded))
    preserved = sum(
        expanded[table].get(key) == value
        for table, rows in original.items()
        for key, value in rows.items()
    )
    if preserved != sum(map(len, original.values())):
        raise ValueError("Expansion changed an original record")
    dump(root / "original.json", original)
    dump(root / "expanded.json", expanded)
    for label, data in (("original", original), ("expanded", expanded)):
        with sqlite3.connect(root / f"{label}.sqlite") as db:
            for table, rows in data.items():
                db.execute(f'CREATE TABLE "{table}" (id TEXT PRIMARY KEY, payload TEXT NOT NULL)')
                db.executemany(
                    f'INSERT INTO "{table}" VALUES (?,?)',
                    [(key, json.dumps(value)) for key, value in rows.items()],
                )
    task = env.task.model_dump()
    (root / "source-license.txt").write_text((Path(checkout) / "LICENSE").read_text())
    dump(
        root / "task.json",
        {
            "benchmark": "tau-bench",
            "domain": "retail",
            "split": "test",
            "index": TASK_INDEX,
            "revision": PIN,
            **task,
        },
    )
    (root / "policy.md").write_text(env.wiki)
    dump(root / "tools.json", env.tools_info)
    dump(
        root / "preparation.json",
        {
            "original": data_metrics(original),
            "expanded": data_metrics(expanded),
            "original_records_preserved": preserved,
            "expansion_report": built["report"],
            "method": generation["method"],
            "generator_version": generation["version"],
            "seed": seed,
            "checkout": str(Path(checkout).resolve()),
            "source_files": {
                str(p.relative_to(Path(checkout))): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in (Path(checkout) / "tau_bench/envs/retail/data").glob("*.json")
            },
        },
    )
    print(root)


class Decision(Model):
    kind: Literal["program", "message"]
    code: str = ""
    message: str = ""


class UserMessage(Model):
    message: str


def evaluate(env, initial, final, actions):
    """Use a separate checker instance because upstream reward replay mutates its env."""
    from tau_bench.types import Action

    checker = upstream(env)
    checker.data_load_func = lambda: copy.deepcopy(initial)
    checker.data = copy.deepcopy(final)
    checker.actions = [Action.model_validate(a) for a in actions]
    before = checker.get_data_hash()
    reward = checker.calculate_reward()
    return {
        "reward": reward.reward,
        "details": reward.info.model_dump(),
        "actual_state_hash": before,
    }


def run_condition(checkout, destination, condition, backend="gateway"):
    env = upstream(checkout)
    from tau_bench.envs.user import LLMUserSimulationEnv
    from tau_bench.types import Action

    root = Path(destination).resolve()
    out = root / condition
    out.mkdir(exist_ok=False)
    initial = json.loads((root / f"{condition}.json").read_text())
    env.data_load_func = lambda: copy.deepcopy(initial)
    # Env.step computes reward on STOP; upstream's checker replays gold actions
    # into that same environment. Preserve the actual rollout for honest scoring.
    original_reward = env.calculate_reward

    def preserving_reward():
        actual_data, actual_actions = copy.deepcopy(env.data), list(env.actions)
        try:
            return original_reward()
        finally:
            env.data, env.actions = actual_data, actual_actions

    env.calculate_reward = preserving_reward
    started = time.monotonic()

    class CLIUser(LLMUserSimulationEnv):
        def __init__(self):
            self.messages, self.total_cost = [], 0.0

        def generate_next_message(self, messages):
            response = model_cli.call(
                "Continue this user-simulation conversation. Follow its system instructions. Return only the user's next message.\n"
                + json.dumps(messages),
                UserMessage,
                out / "user",
                backend=backend,
            )
            self.messages.append({"role": "assistant", "content": response.message})
            return response.message

    env.user = CLIUser()
    observation = env.reset(TASK_INDEX).observation
    history = [{"role": "user", "content": observation}]
    transcript = [{"kind": "user", "content": observation}]
    policy = env.wiki
    prompt = (
        "You are the retail service agent. Follow the policy and solve the user's request. "
        "Choose kind=program to call a tool via a Python program, or kind=message to speak to the user. "
        "For programs use only assignments, literals, lists/dicts, subscripts, and if/else. "
        "No imports, loops, builtins, attributes, or arithmetic. Call exactly one tool by its plain name with named arguments. "
        "Always assign result to a dictionary containing the tool's returned value, e.g. value=get_user_details(user_id='...'); result={'value':value}. "
        "Variables do not persist between turns. Never guess tool outputs or use task answer keys. "
        "Tool outputs are decoded from JSON when possible. Errors are returned as strings. "
        "Use kind=message to obtain confirmation before updating any record. Do not put a user message in a program.\nPOLICY:\n"
        + policy
        + "\nTOOLS:\n"
        + json.dumps(env.tools_info)
    )
    completed, failure = False, None
    try:
        for turn in range(24):
            decision = model_cli.call(
                prompt + "\nCONVERSATION:\n" + json.dumps(history),
                Decision,
                out / "agent",
                backend=backend,
            )
            if decision.kind == "message":
                if not decision.message:
                    raise ValueError("Empty agent message")
                response = env.step(Action(name="respond", kwargs={"content": decision.message}))
                transcript.append({"kind": "assistant", "content": decision.message})
                transcript.append({"kind": "user", "content": response.observation})
                history.extend(
                    [
                        {"role": "assistant", "content": decision.message},
                        {"role": "user", "content": response.observation},
                    ]
                )
                if response.done:
                    completed = True
                    break
            else:
                calls = []

                class Tools:
                    def call(self, name, arguments, calls=calls):
                        if calls or name not in env.tools_map or name == "transfer_to_human_agents":
                            raise ValueError(
                                "Use one documented tool per program; no transfer in this case"
                            )
                        action = Action(name=name, kwargs=arguments)
                        response = env.step(action)
                        try:
                            value = json.loads(response.observation)
                        except (json.JSONDecodeError, TypeError):
                            value = response.observation
                        calls.append({"name": name, "arguments": arguments, "output": value})
                        return value

                execution_started = time.monotonic()
                result = execute(decision.code, Tools())
                if len(calls) != 1:
                    raise ValueError("Program must execute exactly one tool call")
                transcript.append(
                    {
                        "kind": "program",
                        "code": decision.code,
                        "calls": calls,
                        "result": result,
                        "execution_ms": round((time.monotonic() - execution_started) * 1000, 3),
                    }
                )
                history.extend(
                    [
                        {"role": "assistant_program", "content": decision.code},
                        {"role": "execution", "content": result},
                    ]
                )
            dump(out / "progress.json", {"turns": turn + 1, "transcript": transcript})
    except (ValueError, TypeError, KeyError, IndexError, SyntaxError) as exc:
        failure = f"{type(exc).__name__}: {exc}"
    final = copy.deepcopy(env.data)
    actual_actions = [a.model_dump() for a in env.actions]
    check = evaluate(checkout, initial, final, actual_actions)
    noop = evaluate(checkout, initial, initial, [])
    partial = copy.deepcopy(initial)
    first = env.task.actions[0]
    env.tools_map[first.name].invoke(partial, **first.kwargs)
    partial_check = evaluate(checkout, initial, partial, [first.model_dump()])
    changes = [
        {"table": table, "key": key, "before": initial[table].get(key), "after": value}
        for table, rows in final.items()
        for key, value in rows.items()
        if initial[table].get(key) != value
    ]
    tool_calls = [
        call for entry in transcript if entry["kind"] == "program" for call in entry["calls"]
    ]
    calls = [
        (role, json.loads(line))
        for role in ("agent", "user")
        if (out / role / "calls.jsonl").exists()
        for line in (out / role / "calls.jsonl").read_text().splitlines()
    ]
    report = {
        "condition": condition,
        "backend": backend,
        "completed": completed,
        "failure": failure,
        "official_check": check,
        "noop_control": noop,
        "partial_control": partial_check,
        "wall_seconds": round(time.monotonic() - started, 3),
        "tool_calls": len(tool_calls),
        "tool_errors": sum(
            isinstance(c["output"], str) and c["output"].startswith("Error:") for c in tool_calls
        ),
        "programs": sum(t["kind"] == "program" for t in transcript),
        "agent_messages": sum(t["kind"] == "assistant" for t in transcript),
        "model_calls": {role: sum(r == role for r, _ in calls) for role in ("agent", "user")},
        "reported_tokens": sum(c.get("usage", {}).get("total_tokens", 0) for _, c in calls),
        "reported_cost_usd": round(sum(c.get("cost_usd") or 0 for _, c in calls), 6),
        "changed_records": len(changes),
        "refund_total": round(
            sum(
                p["amount"]
                for change in changes
                if change["table"] == "orders"
                for p in change["after"]["payment_history"][
                    len(change["before"]["payment_history"]) :
                ]
                if p["transaction_type"] == "refund"
            ),
            2,
        ),
        "transcript": transcript,
        "changes": changes,
        "actions": actual_actions,
    }
    dump(out / "final.json", final)
    dump(out / "report.json", report)
    print(
        json.dumps(
            {k: v for k, v in report.items() if k not in {"transcript", "changes", "actions"}},
            indent=2,
        )
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["prepare", "run"])
    parser.add_argument("--checkout", type=Path, default=Path("runs/tau-bench-upstream"))
    parser.add_argument("--output", type=Path, default=Path("runs/benchmark-retail-114"))
    parser.add_argument("--condition", choices=["original", "expanded"], default="expanded")
    parser.add_argument("--backend", choices=["grok", "claude", "gateway"], default="gateway")
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()
    if args.mode == "prepare":
        prepare(args.checkout, args.output, args.seed)
    else:
        upstream(args.checkout)
        run_condition(args.checkout, args.output, args.condition, args.backend)


if __name__ == "__main__":
    main()
