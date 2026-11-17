"""Validate task rewards against pinned real tools, without executing a model."""

import argparse
import json
from pathlib import Path

from training.runner import run_suite
from training.tasks import load_tasks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tasks", type=Path, required=True)
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--python", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    tasks = load_tasks(args.tasks)
    if not tasks:
        raise ValueError("Validation requires at least one task")
    args.output.mkdir(parents=True, exist_ok=False)
    retail_manifest = args.output / "retail-tasks.jsonl"
    retail_manifest.write_text(
        "".join(t.model_dump_json() + "\n" for t in tasks if t.domain == "retail")
    )
    counts = {}
    state_hashes = {}
    controls = ["reference", "noop", "fabricated", "no_confirmation"]
    if any(task.domain == "retail" for task in tasks):
        controls.append("wrong_reason")
    for control in controls:
        output = args.output / control
        run_suite(
            retail_manifest if control == "wrong_reason" else args.tasks,
            args.checkout,
            output,
            python=args.python,
            modes=("direct", "ptc"),
            control=control,
        )
        rows = [json.loads(line) for line in (output / "rollouts.jsonl").read_text().splitlines()]
        for row in rows:
            assert row["policy_source"] == "scripted" and not row["eligible_for_rl"]
            assert row["policy_error"] is None
            assert row["reward"] == (1 if control == "reference" else 0), row
            assert row["verification"]["passed"] == (control == "reference")
            metrics = row["metrics"]
            assert metrics["tool_errors"] == 0
            if control == "reference":
                key = row["task_id"]
                previous = state_hashes.setdefault(key, metrics["final_state_hash"])
                assert previous == metrics["final_state_hash"]
            else:
                assert metrics["final_state_hash"] == metrics["initial_state_hash"]
            if control in {"no_confirmation", "wrong_reason"}:
                assert metrics["policy_violations"] > 0
                assert metrics["policy_blocks"] == metrics["policy_violations"]
        counts[control] = len(rows)
    report = {
        "passed": True,
        "episodes": sum(counts.values()),
        "controls": counts,
        "scope": "Real pinned tau2 cancellation tools and custom task evaluator; no model or official benchmark score",
    }
    (args.output / "validation.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
