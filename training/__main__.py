"""Task preparation, rollout/evaluation, and statistics export CLI."""

import argparse
import json
from pathlib import Path

from expander.config import load_project_env

from .runner import export_sft, run_suite
from .tasks import prepare


def main():
    load_project_env()
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prep = commands.add_parser("prepare")
    prep.add_argument("--snapshots", type=Path, required=True)
    prep.add_argument("--checkout", type=Path, required=True)
    prep.add_argument("--output", type=Path, required=True)
    prep.add_argument("--per-domain", type=int, default=4)
    prep.add_argument("--domains", nargs="+", choices=["retail", "airline"])
    prep.add_argument("--split", choices=["train", "dev", "test"], default="dev")
    run = commands.add_parser("run")
    run.add_argument("--tasks", type=Path, required=True)
    run.add_argument("--checkout", type=Path, required=True)
    run.add_argument("--python", type=Path, required=True)
    run.add_argument("--output", type=Path, required=True)
    run.add_argument("--policy", choices=["scripted", "gateway"], default="scripted")
    run.add_argument(
        "--control",
        choices=["reference", "noop", "fabricated", "no_confirmation", "wrong_reason"],
        default="reference",
    )
    run.add_argument("--modes", nargs="+", choices=["direct", "ptc"], default=["direct"])
    run.add_argument("--members", type=int, default=1)
    run.add_argument("--limit", type=int)
    run.add_argument("--reward-config", type=Path)
    export = commands.add_parser("export-sft")
    export.add_argument("source", type=Path)
    export.add_argument("destination", type=Path)
    args = parser.parse_args()
    if args.command == "prepare":
        tasks = prepare(
            args.snapshots,
            args.checkout,
            args.output,
            per_domain=args.per_domain,
            split=args.split,
            domains=args.domains,
        )
        print(json.dumps({"tasks": len(tasks), "split": args.split}))
    elif args.command == "run":
        config = json.loads(args.reward_config.read_text()) if args.reward_config else None
        result = run_suite(
            args.tasks,
            args.checkout,
            args.output,
            python=args.python,
            modes=args.modes,
            policy=args.policy,
            control=args.control,
            members=args.members,
            limit=args.limit,
            reward_config=config,
        )
        print(json.dumps(result))
    else:
        print(json.dumps(export_sft(args.source, args.destination)))


if __name__ == "__main__":
    main()
