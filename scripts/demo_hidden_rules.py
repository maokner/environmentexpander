"""Plant two hidden hotel rules, prove them, and package agent files apart from ground truth.

The rules come from the November 16 and 20 meetings: front desks upgrade couples more
often, and signature hotels silently decline guests without a loyalty membership.

The demo builds the planted environment, an unplanted control with the same recipe minus
its conditional cases, and a copy whose docs disclose the rules. It then measures how
many readable bookings an agent needs before each pattern is statistically visible.
No model is called.

Outputs go to a new directory under runs/:
  summary.json             every measurement below
  handoff/agent/           what an agent may see: clean.sqlite, docs.md, tools.json
  handoff/ground_truth/    hidden_rules.json and concrete rule instances for task authors
"""

import argparse
import json
import random
import shutil
from datetime import datetime
from pathlib import Path

from expander.database import connect
from expander.engine import audit_expansion, build
from expander.examples import create_example
from expander.hidden_rules import audit_hidden_rules, contrast, instances, split_rows
from expander.spec import Recipe

SAMPLE_SIZES = (25, 50, 100, 200, 400, 800)
TRIALS = 200


def without_cases(recipe):
    data = recipe.model_dump()
    for entity in data["entities"]:
        for gen in entity["generators"].values():
            gen["cases"] = []
    data["hidden_rules"] = []
    return Recipe.model_validate(data)


def detection_curve(rows, rule, rng):
    """Share of random row samples in which the planted contrast reaches the rule's z bar."""
    direction = 1 if rule.share_when > rule.share_otherwise else -1
    curve = []
    for size in SAMPLE_SIZES:
        if size > len(rows):
            break
        hits = sum(
            contrast(rng.sample(rows, size), direction, rule.min_z, 1)["passed"]
            for _ in range(TRIALS)
        )
        curve.append({"rows_read": size, "detected_fraction": hits / TRIALS})
    return curve


def brief(rule_result):
    planted, found = rule_result["planted"], rule_result["discoverable"]
    return {
        "id": rule_result["id"],
        "passed": rule_result["passed"],
        "planted_when": f"{planted['when']['effect_rows']}/{planted['when']['rows']} "
        f"(planted {planted['when']['planted_share']:.0%})",
        "planted_otherwise": f"{planted['otherwise']['effect_rows']}/{planted['otherwise']['rows']} "
        f"(planted {planted['otherwise']['planted_share']:.0%})",
        "z": found["z"],
        "disclosures": len(rule_result["hidden"]["disclosures"]),
        "failures": rule_result["failures"],
    }


def run(work):
    source = create_example("hotel-hidden-rules", work / "environment")
    recipe = Recipe.model_validate_json((source / "recipe.json").read_text())
    planted = build(source, recipe, work / "builds", allow_model=False)
    folder = work / "builds" / planted["id"]
    control = build(source, without_cases(recipe), work / "builds", allow_model=False)
    control_audit = audit_expansion(
        source, recipe, work / "builds" / control["id"] / "clean.sqlite"
    )
    leaked = work / "leaked-docs"
    leaked.mkdir()
    (leaked / "docs.md").write_text(
        (source / "docs.md").read_text()
        + "Front desks often upgrade couples.\n"
        + "Signature hotels only accept loyalty members.\n"
    )
    shutil.copy(source / "tools.json", leaked / "tools.json")
    rng = random.Random(recipe.seed)
    curves, examples = {}, {}
    with (
        connect(folder / "clean.sqlite", True) as db,
        connect(source / "seed.sqlite", True) as seed_db,
    ):
        leak_audit = audit_hidden_rules(db, seed_db, recipe.hidden_rules, leaked)
        for rule in recipe.hidden_rules:
            seed_rows, generated = split_rows(db, seed_db, rule)
            curves[rule.id] = detection_curve(seed_rows + generated, rule, rng)
            examples[rule.id] = instances(db, seed_db, rule, limit=20)
        views = {
            "upgrade_rate_by_party_type": [
                dict(row)
                for row in db.execute("""SELECT g.party_type, count(*) AS confirmed_stays,
                    round(avg(b.room_upgraded), 3) AS upgrade_rate
                    FROM bookings b JOIN guests g ON g.id = b.guest_id
                    WHERE b.status = 'confirmed' GROUP BY g.party_type ORDER BY g.party_type""")
            ],
            "decline_rate_by_tier_and_loyalty": [
                dict(row)
                for row in db.execute("""SELECT h.tier, g.loyalty, count(*) AS bookings,
                    round(avg(b.status = 'declined'), 3) AS decline_rate
                    FROM bookings b JOIN hotels h ON h.id = b.hotel_id
                    JOIN guests g ON g.id = b.guest_id
                    GROUP BY h.tier, g.loyalty ORDER BY h.tier, g.loyalty""")
            ],
        }
    agent = work / "handoff" / "agent"
    truth = work / "handoff" / "ground_truth"
    agent.mkdir(parents=True)
    truth.mkdir(parents=True)
    for name in ("clean.sqlite", "docs.md", "tools.json"):
        shutil.copy(folder / name, agent / name)
    shutil.copy(folder / "hidden_rules.json", truth / "hidden_rules.json")
    (truth / "instances.json").write_text(json.dumps(examples, indent=2) + "\n")
    report = planted["report"]
    summary = {
        "planted_build": planted["id"],
        "control_build": control["id"],
        "rows": {t["table"]: t["after"] for t in report["tables"]},
        "planted": [brief(r) for r in report["hidden_rules"]["rules"]],
        "unplanted_control": [brief(r) for r in control_audit["hidden_rules"]["rules"]],
        "leaked_docs": [brief(r) for r in leak_audit["rules"]],
        "agent_views": views,
        "detection_curves": curves,
        "detection_trials": TRIALS,
    }
    assert all(r["passed"] for r in summary["planted"])
    assert not any(r["passed"] for r in summary["unplanted_control"])
    assert all(r["disclosures"] for r in summary["leaked_docs"])
    (work / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary


def show(summary, work):
    print(f"Demo files: {work}")
    print(f"Rows: {summary['rows']}")
    for label in ("planted", "unplanted_control", "leaked_docs"):
        print(f"\n{label.replace('_', ' ').capitalize()}:")
        for r in summary[label]:
            status = "PASS" if r["passed"] else "FAIL"
            print(
                f"  {status} {r['id']}: when {r['planted_when']}, "
                f"otherwise {r['planted_otherwise']}, z {r['z']}, disclosures {r['disclosures']}"
            )
    print("\nWhat an agent can compute from the readable tables:")
    for name, rows in summary["agent_views"].items():
        print(f"  {name}:")
        for row in rows:
            print("   ", " | ".join(f"{k}={v}" for k, v in row.items()))
    print(f"\nChance the pattern reaches z >= 4 in a random sample ({TRIALS} trials):")
    for rule, curve in summary["detection_curves"].items():
        cells = ", ".join(f"{c['rows_read']} rows {c['detected_fraction']:.0%}" for c in curve)
        print(f"  {rule}: {cells}")
    print(f"\nAgent files: {work / 'handoff/agent'}")
    print(f"Ground truth: {work / 'handoff/ground_truth'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", type=Path, help="New directory for demo files")
    args = parser.parse_args()
    work = args.output or Path("runs") / (
        "hidden-rules-" + datetime.now().strftime("%Y%m%d-%H%M%S")
    )
    if work.exists():
        parser.error("Output directory already exists; choose a new one")
    work.mkdir(parents=True)
    show(run(work), work)


if __name__ == "__main__":
    main()
