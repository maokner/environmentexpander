"""Large tau2 retail release with real-world customer identities and seed-like records.

Run with the pinned tau2 worker interpreter, which also has this project installed:

    runs/tau2-venv/bin/python scripts/retail_seed_style_release.py

Generation is code only, using reviewed DeepSeek identity and address vocabularies.
Customers get unique real-world names, emails and addresses instead of the seed's
placeholders, while system identifiers, payment methods and orders follow the seed. The
build must pass the seed-policy audit, all 13 behavior checks, an independent SQL recount
and the native tau2 tools, as the November 19 release did. Business records must pass a
lexical two-sample test against the seed and a blind DeepSeek judge, populations must pass
checks that look across all customers at once, and identities must be unique, follow the
reviewed real-world mix, and pass a DeepSeek review for fake-looking customers. Earlier
releases are scored with the same tests for comparison.
"""

import argparse
import copy
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from expander.blind_judge import identity_judge, judge
from expander.fidelity import (
    retail_departures,
    retail_exact_rules,
    retail_fidelity,
    retail_identities,
    retail_population,
)
from expander.retail_coverage import load_behaviors, retail_coverage
from expander.retail_generation import generate_retail
from expander.snapshots import publish
from expander.tau_expansion import audit, components, digest, save
from scripts.retail_behavior_release import (
    compare,
    examples,
    independent_counts,
    native_operations,
    project,
    seed_self_audit,
    sha256,
    split,
)

RECIPE = ROOT / "recipes/retail-release.json"
GEOGRAPHY = ROOT / "recipes/retail-geography-vocabulary.json"
IDENTITY = ROOT / "recipes/retail-identity-vocabulary.json"
CHECKOUT = ROOT / "runs/tau2-upstream"
PREVIOUS = ROOT / "runs/retail-r2-20261118/retail/expanded.json"
NOVEMBER_18 = ROOT / "runs/release-20261118/retail/expanded.json"
FIRST_NOVEMBER_30 = ROOT / "runs/retail-r3-20261130/retail/expanded.json"
NOVEMBER_30 = ROOT / "runs/retail-r4-20261130/retail/expanded.json"
DECEMBER_3 = ROOT / "runs/retail-r5-20261203/retail/expanded.json"
RELEASE = "retail-r6-20261211"
OUT = ROOT / "runs" / RELEASE
JUDGE_MAX_ACCURACY = 0.6
# Identity review: at most 10% of generated customers may be flagged as fake, and the
# judge must flag at least 75% of the November 30 placeholder identities used as controls.
IDENTITY_MAX_FLAG_RATE = 0.1
IDENTITY_MIN_CONTROL_RATE = 0.75
# Customers live in the seed's states in the seed's state mix, and within a state in its
# cities by population, the seed's 20 cities included, with no extra weight on those.
SEED_CITY_SHARE = None


def cohort(original, data):
    return {
        "users": {k: v for k, v in data["users"].items() if k not in original["users"]},
        "orders": {k: v for k, v in data["orders"].items() if k not in original["orders"]},
        "products": data["products"],
    }


def pairs(data):
    return [(u, [data["orders"][o] for o in u["orders"]]) for u in data["users"].values()]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUT)
    parser.add_argument("--customers", type=int, default=20000)
    parser.add_argument("--seed", type=int, default=20261130)
    parser.add_argument("--judge-rounds", type=int, default=10)
    args = parser.parse_args()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    behaviors, recipe = load_behaviors(RECIPE)
    generation = recipe["generation"]
    geography = json.loads(GEOGRAPHY.read_text())
    assert geography["reviewed"], "Review the DeepSeek address vocabulary before building"
    identity = json.loads(IDENTITY.read_text())
    assert identity["reviewed"], "Review the DeepSeek identity vocabulary before building"
    pristine = json.loads((CHECKOUT / "data/tau2/domains/retail/db.json").read_text())
    before = digest(pristine)

    start = time.perf_counter()
    expanded, manifest = generate_retail(
        copy.deepcopy(pristine),
        [f"new_{i}" for i in range(args.customers)],
        args.seed,
        payment_sources=generation["payment_sources"],
        geography_vocabulary=geography,
        identity_vocabulary=identity,
        seed_city_share=SEED_CITY_SHARE,
        unique_baskets=generation["unique_baskets"],
        reference=pristine,
        split_shipment_rate=generation["split_shipment_rate"],
        style="seed",
    )
    departures = retail_departures(
        split_shipment_rate=generation["split_shipment_rate"],
        repeated_items=manifest["repeated_items"],
    )
    seconds = round(time.perf_counter() - start, 2)
    assert digest(pristine) == before
    additions = split(pristine, expanded)
    print(
        "generated",
        len(additions["users"]),
        "customers",
        len(additions["orders"]),
        "orders in",
        seconds,
        "s",
        flush=True,
    )

    validation = audit(pristine, additions, "retail", unique_baskets=False, policy="seed")
    coverage = retail_coverage(pristine, additions, behaviors)
    projection = out / "projection.sqlite"
    project(projection, pristine, expanded)
    sql = compare(coverage, independent_counts(projection))
    projection.unlink()
    print(
        "audit",
        validation["passed"],
        "coverage",
        coverage["passed"],
        coverage["failed"],
        flush=True,
    )

    fidelity = retail_fidelity(pristine, cohort(pristine, expanded), personal=False)
    population = retail_population(pristine, cohort(pristine, expanded))
    identities = retail_identities(
        pristine, cohort(pristine, expanded), identity, geography=geography
    )
    exact = retail_exact_rules(pristine, cohort(pristine, expanded), departures=departures)
    comparisons, population_comparisons, identity_comparisons = {}, {}, {}
    exact_comparisons = {}
    earlier_releases = {}
    for name, path in (
        ("november_18", NOVEMBER_18),
        ("november_19", PREVIOUS),
        ("first_november_30", FIRST_NOVEMBER_30),
        ("november_30", NOVEMBER_30),
        ("december_3", DECEMBER_3),
    ):
        if path.exists():
            earlier = cohort(pristine, json.loads(path.read_text()))
            earlier_releases[name] = earlier
            comparisons[name] = retail_fidelity(pristine, earlier, personal=False)
            population_comparisons[name] = retail_population(pristine, earlier)
            identity_comparisons[name] = retail_identities(
                pristine, earlier, identity, geography=geography
            )
            exact_comparisons[name] = retail_exact_rules(pristine, earlier, departures=departures)
    print(
        "identities",
        identities["passed"],
        {k: v["passed"] for k, v in identities["checks"].items()},
        {k: v["passed"] for k, v in identity_comparisons.items()},
        flush=True,
    )
    print(
        "exact rules",
        exact["passed"],
        exact["failed"],
        {k: len(v["failed"]) for k, v in exact_comparisons.items()},
        flush=True,
    )
    print(
        "population",
        population["passed"],
        {k: v["passed"] for k, v in population["checks"].items()},
        {k: v["passed"] for k, v in population_comparisons.items()},
        flush=True,
    )
    print(
        "fidelity users",
        fidelity["users"]["auc"],
        "orders",
        fidelity["orders"]["auc"],
        {k: (v["users"]["auc"], v["orders"]["auc"]) for k, v in comparisons.items()},
        flush=True,
    )

    real = pairs(pristine)
    # Personal fields are left out here; the identity judge below reviews them.
    blind = {
        "max_accuracy": JUDGE_MAX_ACCURACY,
        "this_release": judge(
            real,
            pairs(cohort(pristine, expanded) | {"orders": expanded["orders"]}),
            rounds=args.judge_rounds,
            per_side=8,
            seed=args.seed,
            log_dir=out / "judge-calls",
            cache_dir=ROOT / "runs/cache",
            mask_personal=True,
        ),
    }
    if PREVIOUS.exists():
        previous = json.loads(PREVIOUS.read_text())
        blind["november_19"] = judge(
            real,
            pairs(cohort(pristine, previous) | {"orders": previous["orders"]}),
            rounds=3,
            per_side=8,
            seed=args.seed,
            log_dir=out / "judge-calls-previous",
            cache_dir=ROOT / "runs/cache",
            mask_personal=True,
        )
    generated_users = list(cohort(pristine, expanded)["users"].values())
    controls = list(earlier_releases["november_30"]["users"].values())
    identity_review = {
        "max_flag_rate": IDENTITY_MAX_FLAG_RATE,
        "min_control_flag_rate": IDENTITY_MIN_CONTROL_RATE,
        "controls": "November 30 release customers, whose identities copy the seed's placeholders",
        "this_release": identity_judge(
            generated_users,
            controls,
            rounds=args.judge_rounds,
            per_round=16,
            controls_per_round=4,
            seed=args.seed,
            log_dir=out / "identity-judge-calls",
            cache_dir=ROOT / "runs/cache",
        ),
    }
    if "november_19" in earlier_releases:
        identity_review["november_19"] = identity_judge(
            list(earlier_releases["november_19"]["users"].values()),
            controls,
            rounds=3,
            per_round=16,
            controls_per_round=4,
            seed=args.seed,
            log_dir=out / "identity-judge-calls-previous",
            cache_dir=ROOT / "runs/cache",
        )
    print(
        "identity judge",
        identity_review["this_release"]["generated_flag_rate"],
        identity_review["this_release"]["control_flag_rate"],
        "november 19",
        identity_review.get("november_19", {}).get("generated_flag_rate"),
        flush=True,
    )
    print(
        "judge accuracy",
        blind["this_release"]["mean_accuracy"],
        "previous",
        blind.get("november_19", {}).get("mean_accuracy"),
        flush=True,
    )

    native = native_operations(expanded, additions)

    target = out / "retail"
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    model, toolkit = components("retail", CHECKOUT)
    checked = model.model_validate(expanded)
    revision = subprocess.check_output(
        ["git", "-C", str(CHECKOUT), "rev-parse", "HEAD"], text=True
    ).strip()
    report = {
        "domain": "retail",
        "release": RELEASE,
        "style": "seed",
        "unique_baskets": generation["unique_baskets"],
        "audit_policy": "seed",
        "source_revision": revision,
        "source_repository": "https://github.com/sierra-research/tau2-bench",
        "original_hash": digest(pristine),
        "additions_hash": digest(additions),
        "expanded_hash": digest(expanded),
        "counts_added": {t: len(r) for t, r in additions.items()},
        "generation_seconds": seconds,
        "generation": manifest,
        "identity_vocabulary": {
            "file": "recipes/retail-identity-vocabulary.json",
            "sha256": sha256(IDENTITY),
            "provenance": identity["provenance"],
        },
        "seed_city_share": SEED_CITY_SHARE,
        "geography_vocabulary": {
            "file": "recipes/retail-geography-vocabulary.json",
            "sha256": sha256(GEOGRAPHY),
            "provenance": geography["provenance"],
        },
        "model_calls_during_generation": 0,
        "status": "candidate",
        "training_ready": False,
    }
    for name, value in [
        ("original", pristine),
        ("additions", additions),
        ("expanded", expanded),
        ("report", report),
        ("tools", [t.openai_schema for t in toolkit(checked).get_tools().values()]),
    ]:
        save(target / f"{name}.json", value)
    shutil.copyfile(CHECKOUT / "LICENSE", target / "source-license.txt")
    shutil.copyfile(CHECKOUT / "data/tau2/domains/retail/policy.md", target / "policy.md")
    publish(target, target / "snapshot", CHECKOUT)
    project(target / "retail.sqlite", pristine, expanded)

    receipts = {
        "recipe_sha256": sha256(RECIPE),
        "seed_self_audit": seed_self_audit(pristine),
        "audit_seed_policy": {"passed": validation["passed"], "errors": validation["errors"][:20]},
        "coverage_passed": coverage["passed"],
        "coverage_failed": coverage["failed"],
        "coverage": coverage,
        "independent_sql": sql,
        "independent_sql_agrees": all(v["agree"] for v in sql.values()),
        "seed_format_mismatches": manifest["seed_format_mismatches"],
        "fidelity": fidelity,
        "fidelity_comparisons": comparisons,
        "population": population,
        "population_comparisons": population_comparisons,
        "identities": identities,
        "identity_comparisons": identity_comparisons,
        "exact_rules": exact,
        "exact_rule_comparisons": exact_comparisons,
        "identity_review": identity_review,
        "blind_judge": blind,
        "native": native,
        "examples": examples(pristine, additions),
        "files_sha256": {p.name: sha256(p) for p in sorted(target.iterdir()) if p.is_file()},
    }
    save(out / "acceptance.json", receipts)
    gates = {
        "audit": validation["passed"],
        "behavior_coverage": coverage["passed"],
        "independent_sql": receipts["independent_sql_agrees"],
        "system_identifier_formats": not any(manifest["seed_format_mismatches"].values()),
        "users_indistinguishable": fidelity["users"]["passed"],
        "orders_indistinguishable": fidelity["orders"]["passed"],
        "population_realistic": population["passed"],
        "identities_unique_and_realistic": identities["passed"],
        "exact_rules": exact["passed"],
        "blind_judge": blind["this_release"]["mean_accuracy"] <= JUDGE_MAX_ACCURACY,
        "identity_judge": identity_review["this_release"]["generated_flag_rate"]
        <= IDENTITY_MAX_FLAG_RATE
        and identity_review["this_release"]["control_flag_rate"] >= IDENTITY_MIN_CONTROL_RATE,
    }
    save(out / "gates.json", gates)
    print(json.dumps(gates, indent=2))
    assert all(gates.values()), "Release gates failed"


if __name__ == "__main__":
    main()
