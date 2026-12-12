"""Rebuild the SQLite projections at release scale and the hotel example with realism receipts."""

import argparse
import json
import time
from pathlib import Path

from expander.engine import build
from expander.examples import create_example
from expander.spec import Recipe
from expander.tau_expansion import save
from scripts.verify_sqlite_bundles import fixture_specs, probe

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "runs/dataset-audit-IMGuNesM"
SCALE = 50


def realism_summary(report):
    """Per table, the indistinguishability result and any failed realism check."""
    summary = {"passed": report["passed"], "tables": {}}
    for table in report["tables"]:
        checks = {c["id"]: c for c in table["checks"]}
        detector = checks.get("indistinguishable")
        summary["tables"][table["table"]] = {
            "generated_rows": table["generated_rows"],
            "failed": sorted(c["id"] for c in table["checks"] if not c["passed"]),
            "detector_auc": detector and detector["auc"],
            "detector_null_95th": detector and detector["null_auc_95th_percentile"],
            "most_revealing": detector and detector["most_revealing"],
        }
    return summary


def projections(output, fixtures):
    receipts = {}
    for spec in fixture_specs(fixtures):
        spec["budgets"] = {k: v * SCALE for k, v in spec["budgets"].items()}
        start = time.perf_counter()
        receipt = probe(fixtures, output, spec)
        receipt["seconds"] = round(time.perf_counter() - start, 1)
        report = json.loads((Path(receipt["build"]).parent / "report.json").read_text())
        receipt["realism"] = realism_summary(report["realism"])
        receipts[spec["name"]] = receipt
        print(spec["name"], json.dumps(receipt["realism"], indent=1), flush=True)
    return receipts


def hotel(output):
    start = time.perf_counter()
    source = create_example("hotel-hidden-rules", output / "hotel" / "environment")
    recipe = Recipe.model_validate_json((source / "recipe.json").read_text())
    result = build(source, recipe, output / "hotel" / "builds", allow_model=False)
    report = result["report"]
    receipt = {
        "build": str(output / "hotel" / "builds" / result["id"] / "clean.sqlite"),
        "hidden_rules_passed": report["hidden_rules"]["passed"],
        "realism": realism_summary(report["realism"]),
        "seconds": round(time.perf_counter() - start, 1),
    }
    print("hotel", json.dumps(receipt["realism"], indent=1), flush=True)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New directory under runs/")
    parser.add_argument("--fixtures", type=Path, default=FIXTURES)
    args = parser.parse_args()
    args.output.mkdir(parents=True)
    receipts = projections(args.output, args.fixtures)
    receipts["hotel"] = hotel(args.output)
    save(args.output / "verification.json", receipts)


if __name__ == "__main__":
    main()
