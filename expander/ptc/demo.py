"""One-command data expansion, checked tasks, and PTC trajectory export."""

import hashlib
import json
import random
import sqlite3
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from .. import model_cli
from ..database import backup, connect
from ..engine import build, dump
from ..examples import create_example
from ..spec import Generator, Model, Recipe
from .program import CONTRACT, execute
from .tools import TOOL_DOCS, RentalTools


class Program(Model):
    task_id: str
    code: str


class Programs(Model):
    programs: list[Program]


def tasks():
    cases = [
        ("compact", 90, "2026-11-10", "2026-11-13"),
        ("suv", 150, "2026-11-15", "2026-11-19"),
        ("van", 200, "2026-11-20", "2026-11-22"),
        ("compact", 120, "2026-12-01", "2026-12-08"),
        ("suv", 1, "2026-11-10", "2026-11-12"),
        ("van", 50, "2026-11-20", "2026-11-23"),
    ]
    return [
        {
            "id": f"rental-{i + 1}",
            "category": category,
            "max_daily_rate": budget,
            "start_date": start,
            "end_date": end,
            "request": (
                f"Book the cheapest available {category} for pickup {start} and return {end}, "
                f"at no more than ${budget} per day. Tell me the booking ID and total price. "
                "If no vehicle qualifies, report no match and do not create a booking."
            ),
        }
        for i, (category, budget, start, end) in enumerate(cases)
    ]


def reference_program(task):
    arguments = ", ".join(
        f"{key}={task[key]!r}" for key in ("category", "max_daily_rate", "start_date", "end_date")
    )
    dates = f"start_date={task['start_date']!r}, end_date={task['end_date']!r}"
    return (
        f"options = search_vehicles({arguments})\n"
        "if options:\n"
        f"    quote = quote_rental(vehicle_id=options[0]['id'], {dates})\n"
        f"    booking = book_vehicle(vehicle_id=options[0]['id'], {dates})\n"
        "    result = {'status': 'booked', 'booking_id': booking['id'], 'total': quote['total']}\n"
        "else:\n"
        "    result = {'status': 'no_match'}\n"
    )


def verify(before_path, after_path, task, result, trace):
    """Derive the expected outcome from baseline SQL, never from tool assertions."""
    errors = []
    with connect(before_path, True) as before, connect(after_path, True) as after:
        vehicles = [dict(r) for r in before.execute("SELECT * FROM vehicles")]
        old_bookings = [dict(r) for r in before.execute("SELECT * FROM bookings")]
        eligible = sorted(
            (
                v
                for v in vehicles
                if v["category"] == task["category"]
                and v["daily_rate"] <= task["max_daily_rate"]
                and not any(
                    b["vehicle_id"] == v["id"]
                    and b["status"] == "confirmed"
                    and b["start_date"] < task["end_date"]
                    and b["end_date"] > task["start_date"]
                    for b in old_bookings
                )
            ),
            key=lambda v: (v["daily_rate"], v["id"]),
        )
        for table in ("vehicles", "bookings"):
            original = Counter(tuple(r) for r in before.execute(f"SELECT * FROM {table}"))
            current = Counter(tuple(r) for r in after.execute(f"SELECT * FROM {table}"))
            if original - current or (table == "vehicles" and original != current):
                errors.append(f"Changed existing {table}")
        old_ids = {b["id"] for b in old_bookings}
        added = [dict(r) for r in after.execute("SELECT * FROM bookings") if r["id"] not in old_ids]
        if not isinstance(result, dict):
            errors.append("Missing structured result")
        elif not eligible:
            if result != {"status": "no_match"} or added:
                errors.append("No-match case must report no match without creating a booking")
        else:
            vehicle = eligible[0]
            days = (
                date.fromisoformat(task["end_date"]) - date.fromisoformat(task["start_date"])
            ).days
            expected_total = round(vehicle["daily_rate"] * days, 2)
            if len(added) != 1:
                errors.append("Expected exactly one new booking")
            else:
                row = added[0]
                if (
                    row["vehicle_id"] != vehicle["id"]
                    or row["start_date"] != task["start_date"]
                    or row["end_date"] != task["end_date"]
                    or row["status"] != "confirmed"
                ):
                    errors.append("Booking does not satisfy the request or cheapest selection")
                if result != {"status": "booked", "booking_id": row["id"], "total": expected_total}:
                    errors.append("Reported booking ID or total is incorrect")
        names = [call["tool"] for call in trace]
        expected_names = (
            ["search_vehicles", "quote_rental", "book_vehicle"] if eligible else ["search_vehicles"]
        )
        if names != expected_names:
            errors.append("Missing or unexpected tool sequence")
        search_arguments = {
            key: task[key] for key in ("category", "max_daily_rate", "start_date", "end_date")
        }
        if trace and trace[0]["arguments"] != search_arguments:
            errors.append("Search arguments do not match the request")
        if eligible:
            expected_arguments = {
                "vehicle_id": eligible[0]["id"],
                "start_date": task["start_date"],
                "end_date": task["end_date"],
            }
            if any(call["arguments"] != expected_arguments for call in trace[1:]):
                errors.append("Quote or booking arguments do not match the request")
        if after.execute("PRAGMA foreign_key_check").fetchall():
            errors.append("Foreign-key failure")
    return {"passed": not errors, "errors": errors, "matching_vehicles": len(eligible)}


def prepare(root):
    """Expand vehicles, then initialize varied, nonoverlapping booking history via tools."""
    source = create_example("car-rental", root / "source")
    recipe = Recipe.model_validate_json((source / "recipe.json").read_text())
    recipe.name = "Fixed car-rental PTC demo"
    for entity in recipe.entities:
        entity.target_count = 200 if entity.table == "vehicles" else 1
        if entity.table == "vehicles":
            entity.generators["category"] = Generator(
                kind="choice", values=["compact", "compact", "compact", "suv", "suv", "van"]
            )
            entity.generators["description"] = Generator(
                kind="choice",
                values=["Available for rental.", "See vehicle category and daily rate."],
            )
    dump(source / "recipe.json", recipe.model_dump())
    expanded = build(source, recipe, root / "expansion", allow_model=False)
    expansion_path = root / "expansion" / expanded["id"]
    environment = root / "environment.sqlite"
    backup(expansion_path / "clean.sqlite", environment)
    rng = random.Random(7)
    tools = RentalTools(environment)
    created = 0
    for _ in range(1000):
        if created == 99:
            break
        start = date(2026, 11, 1) + timedelta(days=rng.randrange(60))
        end = start + timedelta(days=rng.randint(1, 10))
        try:
            booking = tools.book_vehicle(rng.randint(1, 200), start.isoformat(), end.isoformat())
        except ValueError:
            continue
        created += 1
        if created % 4 == 0:
            with connect(environment) as db:
                db.execute("UPDATE bookings SET status='cancelled' WHERE id=?", (booking["id"],))
    if created != 99:
        raise ValueError("Could not initialize demo history")
    with connect(environment, True) as db:
        summary = {
            "vehicles": db.execute("SELECT count(*) FROM vehicles").fetchone()[0],
            "bookings": db.execute("SELECT count(*) FROM bookings").fetchone()[0],
            "categories": dict(
                db.execute("SELECT category,count(*) FROM vehicles GROUP BY category")
            ),
            "booking_statuses": dict(
                db.execute("SELECT status,count(*) FROM bookings GROUP BY status")
            ),
            "daily_rate_range": list(
                db.execute("SELECT min(daily_rate),max(daily_rate) FROM vehicles").fetchone()
            ),
            "booking_duration_range": list(
                db.execute(
                    "SELECT min(julianday(end_date)-julianday(start_date)),max(julianday(end_date)-julianday(start_date)) FROM bookings"
                ).fetchone()
            ),
            "overlapping_confirmed_bookings": db.execute(
                """SELECT count(*) FROM bookings a JOIN bookings b
                ON a.id<b.id AND a.vehicle_id=b.vehicle_id
                AND a.status='confirmed' AND b.status='confirmed'
                AND a.start_date<b.end_date AND a.end_date>b.start_date"""
            ).fetchone()[0],
            "integrity_check": db.execute("PRAGMA integrity_check").fetchone()[0],
            "foreign_key_errors": len(db.execute("PRAGMA foreign_key_check").fetchall()),
            "environment_sha256": hashlib.sha256(environment.read_bytes()).hexdigest(),
            "expansion_directory": str(expansion_path),
            "history_setup": "99 bookings initialized with fixed RNG seed through booking tools; 24 cancelled",
        }
    dump(root / "dataset.json", summary)
    return environment, summary


def run(destination, backend="gateway", scripted=False, replay=None):
    if scripted and replay:
        raise ValueError("Choose scripted mode or saved-model replay")
    saved = None
    if replay:
        replay = Path(replay).resolve()
        saved_report = json.loads((replay / "report.json").read_text())
        if saved_report["mode"] not in {"model", "replay"}:
            raise ValueError("Replay requires a model-generated run")
        backend = saved_report["backend"]
        saved = json.loads((replay / "programs.json").read_text())
    root = Path(destination).resolve()
    root.mkdir(parents=True, exist_ok=False)
    environment, dataset = prepare(root)
    cases = tasks()
    dump(root / "tasks.json", cases)
    (root / "tools.txt").write_text(TOOL_DOCS + "\n" + CONTRACT)
    if saved is not None:
        if dataset["environment_sha256"] != saved_report["dataset"]["environment_sha256"]:
            raise ValueError("Replay environment differs from the original model run")
        programs = [Program(task_id=key, code=value) for key, value in saved.items()]
    elif scripted:
        programs = [Program(task_id=t["id"], code=reference_program(t)) for t in cases]
    else:
        response = model_cli.call(
            "Write one tool-calling Python program per task. Return task_id and code for every task.\n"
            + TOOL_DOCS
            + "\n"
            + CONTRACT
            + "\nTASKS:\n"
            + json.dumps(cases),
            Programs,
            root,
            backend=backend,
        )
        programs = response.programs
    if len(programs) != len(cases) or {p.task_id for p in programs} != {t["id"] for t in cases}:
        raise ValueError("Expected exactly one program for each task")
    dump(root / "programs.json", {p.task_id: p.code for p in programs})
    results = []
    for task in cases:
        case_dir = root / task["id"]
        case_dir.mkdir()
        case_db = case_dir / "environment.sqlite"
        backup(environment, case_db)
        tools = RentalTools(case_db)
        code = next(p.code for p in programs if p.task_id == task["id"])
        result, error = None, None
        try:
            result = execute(code, tools)
        except (ValueError, TypeError, KeyError, IndexError, SyntaxError, sqlite3.Error) as exc:
            error = f"{type(exc).__name__}: {exc}"
        verification = verify(environment, case_db, task, result, tools.trace)
        if error:
            verification["passed"] = False
            verification["errors"].append(error)
        noop = verify(environment, environment, task, None, [])
        verification["noop_rejected"] = not noop["passed"]
        if not verification["noop_rejected"]:
            verification["passed"] = False
            verification["errors"].append("Verifier accepted the no-op control")
        final = None
        if verification["passed"]:
            final = (
                f"Booking {result['booking_id']} is confirmed. Total: ${result['total']:.2f}."
                if result["status"] == "booked"
                else "No matching vehicle is available within your budget."
            )
        trajectory = {
            "task": task,
            "origin": "scripted" if scripted else "model",
            "replay_from": str(replay) if replay else None,
            "backend": None if scripted else backend,
            "code": code,
            "tool_calls": tools.trace,
            "result": result,
            "verification": verification,
            "final_response": final,
            "final_response_origin": "deterministic renderer",
        }
        dump(case_dir / "trajectory.json", trajectory)
        results.append(trajectory)
    with (root / "trajectories.jsonl").open("w") as stream:
        for trajectory in results:
            stream.write(json.dumps(trajectory) + "\n")
    with (root / "training-candidates.jsonl").open("w") as stream:
        for trajectory in results:
            if not trajectory["verification"]["passed"] or scripted:
                continue
            stream.write(
                json.dumps(
                    {
                        "task_id": trajectory["task"]["id"],
                        "tools": [
                            {
                                "type": "function",
                                "function": {
                                    "name": "execute_python",
                                    "description": "Execute the documented bounded Python subset against rental tools.",
                                    "parameters": {
                                        "type": "object",
                                        "properties": {"code": {"type": "string"}},
                                        "required": ["code"],
                                        "additionalProperties": False,
                                    },
                                },
                            }
                        ],
                        "messages": [
                            {"role": "system", "content": TOOL_DOCS + "\n" + CONTRACT},
                            {"role": "user", "content": trajectory["task"]["request"]},
                            {
                                "role": "assistant",
                                "tool_calls": [
                                    {
                                        "id": "program",
                                        "type": "function",
                                        "function": {
                                            "name": "execute_python",
                                            "arguments": json.dumps({"code": trajectory["code"]}),
                                        },
                                    }
                                ],
                            },
                            {
                                "role": "tool",
                                "tool_call_id": "program",
                                "content": json.dumps(
                                    {
                                        "tool_calls": trajectory["tool_calls"],
                                        "result": trajectory["result"],
                                    }
                                ),
                            },
                            {"role": "assistant", "content": trajectory["final_response"]},
                        ],
                        "provenance": {
                            "backend": backend,
                            "program": "model",
                            "final_response": "renderer",
                        },
                    }
                )
                + "\n"
            )
    report = {
        "dataset": dataset,
        "mode": "replay" if replay else "scripted" if scripted else "model",
        "replay_from": str(replay) if replay else None,
        "backend": None if scripted else backend,
        "tasks": len(results),
        "passed": sum(t["verification"]["passed"] for t in results),
        "noop_rejected": sum(t["verification"]["noop_rejected"] for t in results),
        "training_candidates": 0 if scripted else sum(t["verification"]["passed"] for t in results),
        "cases": [{"task_id": t["task"]["id"], **t["verification"]} for t in results],
        "limitations": [
            "Six fixed-domain demonstration tasks, not a benchmark or training-scale dataset.",
            "Programs use a restricted Python subset and three tools; final responses are rendered.",
            "Training candidates require conversion to the chosen trainer's format.",
        ],
    }
    dump(root / "report.json", report)
    first = results[0]
    lines = [
        "# Car-rental PTC demo",
        "",
        f"Mode: {report['mode']}; passed {report['passed']} of {report['tasks']} tasks.",
        "",
        "The environment contains 200 vehicles and 100 bookings.",
        "It has no overlapping confirmed bookings or foreign-key failures.",
        "",
        "## Example request",
        "",
        first["task"]["request"],
        "",
        "## Program",
        "",
        "```python",
        first["code"].rstrip(),
        "```",
        "",
        "## Actual tool execution",
        "",
    ]
    for call in first["tool_calls"]:
        output = call["result"]
        if isinstance(output, list):
            output = {"matching_vehicles": len(output), "cheapest": output[0] if output else None}
        lines.append(f"- `{call['tool']}` returned `{json.dumps(output)}`.")
    lines.extend(
        [
            "",
            "## Result",
            "",
            first["final_response"] or "Task failed; inspect trajectory.json.",
            "",
            "The final sentence is rendered from the execution result.",
            "Programs in model mode come from the selected backend.",
            "",
            "## Checks",
            "",
        ]
    )
    for case in report["cases"]:
        lines.append(
            f"- {case['task_id']}: {'PASS' if case['passed'] else 'FAIL'}; no-op rejected: {case['noop_rejected']}."
        )
    lines.extend(
        [
            "",
            "These six cases demonstrate the data-to-trajectory path.",
            "They do not establish training-scale quality or post-training gains.",
            "",
        ]
    )
    (root / "demo.md").write_text("\n".join(lines))
    return {"directory": str(root), **report}
