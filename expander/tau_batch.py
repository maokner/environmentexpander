"""Generate and freeze both domains with bounded concurrency and no solver calls."""

import argparse
import hashlib
import importlib.metadata
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .tau_expansion import digest, run, save


def freeze(root, checkout):
    reports = {}
    for domain in ("retail", "airline"):
        directory = root / domain
        report = json.loads((directory / "report.json").read_text())
        source = checkout / "data/tau2/domains" / domain
        original = json.loads((source / "db.json").read_text())
        if digest(original) != report["original_hash"]:
            raise ValueError("Original snapshot differs from the pinned source")
        tasks = json.loads((source / "tasks.json").read_text())
        selected = [t for t in tasks if t["id"] in report["selected_source_task_ids"]]
        if digest(selected) != report["tasks_hash"]:
            raise ValueError("Selected tasks differ from source")
        report["validation"].update(
            source_snapshots_match_pinned_checkout=True, selected_tasks_unchanged=True
        )
        attempts = []
        for attempt_dir in sorted(directory.glob("batch-*-attempt-*")):
            parts = attempt_dir.name.split("-")
            validation_file = attempt_dir / "validation.json"
            if validation_file.exists():
                validation = json.loads(validation_file.read_text())
            else:
                validation = {
                    "passed": False,
                    "interrupted": True,
                    "error": "Invocation interrupted before a validation receipt was written",
                }
                checkpoint = directory / f"accepted-{int(parts[1]):03d}.json"
                proposal = attempt_dir / "proposal.json"
                if (
                    checkpoint.exists()
                    and proposal.exists()
                    and json.loads(checkpoint.read_text()) == json.loads(proposal.read_text())
                ):
                    validation = {
                        "passed": True,
                        "recovered_receipt": True,
                        "note": "Accepted checkpoint included in final combined validation",
                    }
                save(validation_file, validation)
            attempts.append({"batch": int(parts[1]), "attempt": int(parts[3]), **validation})
        report["attempts"] = attempts
        report["recorded_usage_scope"] = (
            "Returned gateway responses only. Interrupted requests without usage receipts are not included."
        )
        calls = [
            json.loads(line)
            for path in directory.glob("batch-*/calls.jsonl")
            for line in path.read_text().splitlines()
        ]
        report["recorded_generation_settings"] = [
            json.loads(value)
            for value in sorted(
                {
                    json.dumps(
                        call.get("generation_settings") or {"recorded": False}, sort_keys=True
                    )
                    for call in calls
                }
            )
        ]
        report["generation_models"] = sorted(
            {model for c in calls for model in (c.get("model_usage") or {})}
        )
        report["generation_usage"] = {
            key: sum((c.get("usage") or {}).get(key, 0) for c in calls)
            for key in ("prompt_tokens", "completion_tokens", "total_tokens")
        }
        save(directory / "report.json", report)
        reports[domain] = report
    (root / "runtime-requirements.txt").write_text(
        "\n".join(
            sorted(
                f"{p.metadata['Name']}=={p.version}"
                for p in importlib.metadata.distributions()
                if p.metadata.get("Name")
            )
        )
        + "\n"
    )
    (root / "review.md").write_text(
        "# Scaled DeepSeek environment review\n\n"
        "Model-written additions passed code checks and await Matt's review.\n"
        "No reference replay, fresh solver or training ran.\n\n"
        + "\n".join(
            f"- {domain}: {json.dumps(report['counts_added'])}."
            for domain, report in reports.items()
        )
        + "\n\nSee each domain's review, accepted/rejected proposals, generation logs and validation reports.\n"
    )
    manifest = {
        "status": "awaiting_human_review",
        "source_revision": reports["retail"]["source_revision"],
        "files": {
            str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*"))
            if p.is_file() and p.name != "manifest.json"
        },
    }
    save(root / "manifest.json", manifest)
    print("FROZEN: " + json.dumps({d: r["counts_added"] for d, r in reports.items()}), flush=True)


def main():
    from .config import load_project_env

    load_project_env()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--customers", type=int, default=1000)
    parser.add_argument("--workers-per-domain", type=int, default=4)
    parser.add_argument("--thinking", choices=("enabled", "disabled"), default="disabled")
    args = parser.parse_args()
    if args.customers <= 0 or args.customers % 10:
        parser.error("customers must be a positive multiple of 10")
    if args.key_file:
        os.environ["EXPANDER_GATEWAY_API_KEY"] = args.key_file.read_text().strip()
    if not os.environ.get("EXPANDER_GATEWAY_API_KEY", "").strip():
        parser.error("Set EXPANDER_GATEWAY_API_KEY or supply a private --key-file")
    os.environ["EXPANDER_GATEWAY_BASE_URL"] = "https://gateway.huanzhimao.com:8443/v1"
    os.environ["EXPANDER_GATEWAY_MODEL"] = "deepseek-flash"
    os.environ["EXPANDER_GATEWAY_MAX_TOKENS"] = "32768"
    os.environ["EXPANDER_GATEWAY_STREAM"] = "1"
    os.environ["EXPANDER_GATEWAY_THINKING"] = args.thinking
    checkout, root = args.checkout.resolve(), args.output.resolve()
    root.mkdir(parents=True, exist_ok=True)

    def generate(domain):
        for retry in range(3):
            try:
                return run(
                    checkout,
                    root / domain,
                    domain,
                    args.customers // 10,
                    users_per_batch=10,
                    workers=args.workers_per_domain,
                    resume=(root / domain).exists(),
                    staged_baskets=(domain == "retail"),
                )
            except ValueError:
                if retry == 2:
                    raise
                print(f"{domain}: resuming retained checkpoints", flush=True)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(generate, ("retail", "airline")))
    freeze(root, checkout)
    if args.key_file:
        args.key_file.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
