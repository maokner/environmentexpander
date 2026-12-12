"""Generate a fresh programmatic retail cohort and publish an executable snapshot.

Customers get real-world identities from the reviewed vocabularies, and wallets, order
histories and baskets are drawn from distributions fitted to the seed and its catalog, with
no model calls.
"""

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

from expander.fidelity import retail_identities
from expander.retail_generation import generate_retail, reviewed_vocabulary
from expander.snapshots import publish, verify_checkout
from expander.tau_expansion import audit, components, digest, save


def generate(checkout, output, seed):
    checkout, output = Path(checkout).resolve(), Path(output).resolve()
    revision = subprocess.check_output(
        ["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True
    ).strip()
    verify_checkout(checkout, revision)
    source = checkout / "data/tau2/domains/retail"
    original = json.loads((source / "db.json").read_text())
    model, tools = components("retail", checkout)
    keys = [f"native_{seed}_{i:04d}" for i in range(len(original["users"]))]
    expanded, generation = generate_retail(
        original,
        keys,
        seed,
        payment_sources=("credit_card", "paypal"),
        reference=original,
        style="seed",
    )
    model.model_validate(expanded)
    additions = {
        table: {key: row for key, row in rows.items() if key not in original[table]}
        for table, rows in expanded.items()
    }
    validation, quality = (
        audit(original, additions, "retail", unique_baskets=False, policy="seed"),
        retail_identities(
            original,
            additions,
            reviewed_vocabulary("identity"),
            geography=reviewed_vocabulary("geography"),
        ),
    )
    if not validation["passed"] or not quality["passed"]:
        raise ValueError("New cohort failed upstream financial/reference/customer checks")
    output.mkdir(parents=True, exist_ok=False)
    generated = output / "generated"
    generated.mkdir()
    for name, value in (
        ("original", original),
        ("additions", additions),
        ("expanded", expanded),
        ("generation", generation),
        ("schema", model.model_json_schema()),
    ):
        save(generated / f"{name}.json", value)
    for name in ("policy.md",):
        (generated / name).write_bytes((source / name).read_bytes())
    (generated / "source-license.txt").write_bytes((checkout / "LICENSE").read_bytes())
    save(
        generated / "tools.json",
        [t.openai_schema for t in tools(model.model_validate(expanded)).get_tools().values()],
    )
    report = {
        "domain": "retail",
        "generator_backend": "programmatic",
        "generator_version": generation["version"],
        "style": "seed",
        "unique_baskets": False,
        "audit_policy": "seed",
        "generation": {"identities": generation["identities"]},
        "generator_source_hashes": {
            name: hashlib.sha256(
                Path(__file__).resolve().parents[1].joinpath("expander", name).read_bytes()
            ).hexdigest()
            for name in (
                "retail_generation.py",
                "retail_identity.py",
                "customer_identity.py",
                "benchmark_quality.py",
            )
        },
        "seed": seed,
        "source_revision": revision,
        "source_checkout": str(checkout),
        "source_repository": "https://github.com/sierra-research/tau2-bench",
        "original_hash": digest(original),
        "additions_hash": digest(additions),
        "expanded_hash": digest(expanded),
        "counts_added": {t: len(r) for t, r in additions.items()},
        "validation": validation,
        "customer_quality": quality,
        "status": "candidate",
        "training_ready": False,
        "method": generation["method"],
    }
    save(generated / "report.json", report)
    publish(generated, output / "snapshot", checkout)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=20261116)
    args = parser.parse_args()
    report = generate(args.checkout, args.output, args.seed)
    print(
        json.dumps(
            {
                "counts_added": report["counts_added"],
                "validation": report["validation"],
                "customer_quality_passed": report["customer_quality"]["passed"],
            }
        )
    )


if __name__ == "__main__":
    main()
