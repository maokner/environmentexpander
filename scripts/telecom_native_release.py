"""Native tau2 telecom -> SQLite -> generic expansion -> native tools, with acceptance receipts.

Stages, all written under runs/$TELECOM_RELEASE (default telecom-native-20261119):

1. Convert the pinned native seed to SQLite and back, requiring exact equality.
2. Import the SQLite seed and expand it with the reviewed recipe recipes/telecom-native.json
   through the generic engine, for several generation seeds.
3. For each build: product audit, independent SQL invariants, lossless export of the
   expanded database to native state and back, and the pinned native worker
   (scripts/telecom_native_worker.py) for reads, writes and reset.
4. Deliberately corrupted copies of the primary build, each with the check expected to fail.

The November 18 telecom release was a different, minimal SQLite projection. Its
"expanded-%" identifiers broke native prefix routing, and it was never loaded natively.
It is preserved unchanged and is not an input here.
"""

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import tomllib
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

from expander.engine import audit_expansion, build
from expander.spec import Recipe
from expander.telecom_native import (
    native_to_sqlite,
    normalize,
    sqlite_to_native,
    table_rows,
)

RELEASE = os.environ.get("TELECOM_RELEASE", "telecom-native-20261119")
OUT = ROOT / "runs" / RELEASE
SEED_TOML = ROOT / "runs/tau2-upstream/data/tau2/domains/telecom/db.toml"
POLICY = ROOT / "runs/tau2-upstream/data/tau2/domains/telecom/main_policy.md"
RECIPE = ROOT / "recipes/telecom-native.json"
WORKER = ROOT / "scripts/telecom_native_worker.py"
TAU2_PYTHON = ROOT / "runs/tau2-venv/bin/python"
SEEDS = [20261119, 20261120, 20261121]
PRIOR_PROJECTION = "runs/release-20261118/projections/telecom"


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save(path, value):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(value, indent=2, ensure_ascii=False, default=str) + "\n")


def cli(*args):
    return subprocess.run(
        [sys.executable, "-m", "expander.cli", *map(str, args)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )


# Independent invariants. These queries are written from the native tool semantics,
# not from the recipe, and do not use the product's audit code.
INVARIANTS = {
    "bill_total_equals_items": """
        SELECT b.bill_id FROM bill b LEFT JOIN bill_line_item i ON i.bill_id = b.bill_id
        GROUP BY b.bill_id HAVING abs(b.total_due - round(coalesce(sum(i.amount), 0), 2)) > 1e-9""",
    "plan_charge_names_own_line_and_price": """
        SELECT i.bill_id, i.position FROM bill_line_item i
        JOIN bill b ON b.bill_id = i.bill_id
        LEFT JOIN line l ON l.line_id = i.line_id
        LEFT JOIN plan p ON p.plan_id = l.plan_id
        WHERE i.item_type = 'Plan Charge' AND i.line_id IS NOT NULL AND (
          l.customer_id IS NOT b.customer_id OR i.amount != p.price_per_month
          OR i.description != p.name || ' - Line ' || l.phone_number OR i.date != b.issue_date)""",
    "generated_bill_charges_each_line_once": """
        SELECT b.bill_id FROM bill b JOIN line l ON l.customer_id = b.customer_id
        WHERE b.position >= 6
        GROUP BY b.bill_id, l.line_id
        HAVING (SELECT count(*) FROM bill_line_item i
                WHERE i.bill_id = b.bill_id AND i.line_id = l.line_id) != 1""",
    "at_most_one_draft_awaiting_overdue": """
        SELECT customer_id, status FROM bill
        WHERE status IN ('Draft', 'Awaiting Payment', 'Overdue')
        GROUP BY customer_id, status HAVING count(*) > 1""",
    "unique_period_per_customer": """
        SELECT customer_id, period_start FROM bill GROUP BY 1, 2 HAVING count(*) > 1""",
    "contiguous_list_positions": """
        SELECT 'line', customer_id FROM line WHERE customer_id IS NOT NULL GROUP BY customer_id
          HAVING min(customer_position) != 0 OR max(customer_position) != count(*) - 1
        UNION ALL SELECT 'bill', customer_id FROM bill GROUP BY customer_id
          HAVING min(customer_position) != 0 OR max(customer_position) != count(*) - 1
        UNION ALL SELECT 'payment', customer_id FROM payment_method GROUP BY customer_id
          HAVING min(position) != 0 OR max(position) != count(*) - 1
        UNION ALL SELECT 'item', bill_id FROM bill_line_item GROUP BY bill_id
          HAVING min(position) != 0 OR max(position) != count(*) - 1""",
    "phone_lookup_unambiguous": """
        WITH numbers AS (
          SELECT customer_id owner, replace(phone_number, '-', '') digits FROM customer
          UNION SELECT customer_id, replace(phone_number, '-', '') FROM line
          WHERE customer_id IS NOT NULL)
        SELECT digits FROM numbers GROUP BY digits HAVING count(DISTINCT owner) > 1""",
    "native_id_prefixes": """
        SELECT line_id FROM line WHERE substr(line_id, 1, 1) != 'L'
        UNION ALL SELECT device_id FROM device WHERE substr(device_id, 1, 1) != 'D'
        UNION ALL SELECT bill_id FROM bill WHERE substr(bill_id, 1, 1) != 'B'""",
    "generated_line_has_own_device": """
        SELECT line_id FROM line WHERE position >= 9 AND (device_id IS NULL
          OR device_id IN (SELECT device_id FROM line GROUP BY device_id HAVING count(*) > 1))""",
    "suspension_date_iff_suspended": """
        SELECT line_id FROM line
        WHERE (status = 'Suspended') != (suspension_start_date IS NOT NULL)""",
    "name_and_birth_date_identify_customer": """
        SELECT full_name, date_of_birth FROM customer GROUP BY 1, 2 HAVING count(*) > 1""",
    "line_item_reference_matches_description": """
        SELECT i.bill_id, i.position FROM bill_line_item i JOIN bill b ON b.bill_id = i.bill_id
        WHERE coalesce(i.line_id, '') != coalesce((
          SELECT CASE WHEN count(*) = 1 THEN max(l.line_id) END FROM line l
          WHERE l.customer_id = b.customer_id
            AND substr(i.description, -length(' - Line ' || l.phone_number))
                = ' - Line ' || l.phone_number), '')""",
}


def invariants(database, seed_database):
    db = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    results = {}
    for name, sql in INVARIANTS.items():
        bad = db.execute(sql).fetchall()
        results[name] = {"violations": len(bad), "examples": [list(r) for r in bad[:5]]}
    seed = table_rows(seed_database)
    final = table_rows(database)
    missing = {
        table: sum(1 for row in rows if row not in final[table]) for table, rows in seed.items()
    }
    results["seed_rows_present_unchanged"] = {
        "violations": sum(missing.values()),
        "examples": [t for t, n in missing.items() if n],
    }
    db.close()
    return {
        "checks": results,
        "passed": all(r["violations"] == 0 for r in results.values()),
    }


def native_worker(seed_native, expanded_native, receipt):
    env = os.environ | {
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        "LOGURU_LEVEL": "WARNING",
    }
    started = time.monotonic()
    result = subprocess.run(
        [str(TAU2_PYTHON), str(WORKER), str(seed_native), str(expanded_native), str(receipt)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env=env,
        timeout=1800,
        check=False,
    )
    report = json.loads(Path(receipt).read_text()) if Path(receipt).exists() else {}
    report["exit_code"] = result.returncode
    report["seconds"] = round(time.monotonic() - started, 3)
    if result.returncode:
        report["stderr_tail"] = result.stderr[-2000:]
    return report


def corrupt(clean, target, sql):
    shutil.copyfile(clean, target)
    db = sqlite3.connect(target)
    db.execute("PRAGMA foreign_keys = ON")
    with db:
        for statement in sql:
            db.execute(statement)
    db.close()


def failing_checks(result):
    joined = result["joined"]
    failed = [
        c["id"]
        for c in joined["owned_children"] + joined["eligible_references"] + joined["derived_fields"]
        if not c["passed"]
    ]
    failed += [c["id"] for c in result["checks"] if c["status"] == "checked" and c["violations"]]
    failed += [f"table:{c['table']}" for c in result["tables"] if not c["passed"]]
    failed += [f"coverage:{b}" for b in result["coverage"]["failed"]]
    return sorted(failed)


def corruption_suite(environment, recipe, clean, seed_sqlite, directory):
    one = "SELECT bill_id FROM bill WHERE position >= 6 AND total_due > 0 ORDER BY position LIMIT 1"
    other_line = """SELECT l.line_id FROM line l WHERE l.position >= 9 AND l.customer_id !=
        (SELECT customer_id FROM bill WHERE bill_id = ({one})) ORDER BY l.position LIMIT 1"""
    first_line = "SELECT line_id FROM line WHERE position >= 9 ORDER BY position LIMIT 1"
    cases = {
        "plan_charge_wrong_price": (
            [
                f"UPDATE bill_line_item SET amount = amount + 1 WHERE bill_id = ({one}) AND position = 0",
                f"UPDATE bill SET total_due = total_due + 1 WHERE bill_id = ({one})",
            ],
            {"derived-bill_line_item"},
            {"plan_charge_names_own_line_and_price"},
        ),
        "bill_total_disagrees_with_items": (
            [f"UPDATE bill SET total_due = total_due + 5 WHERE bill_id = ({one})"],
            {"bill-plan-charges"},
            {"bill_total_equals_items"},
        ),
        "plan_charge_for_another_customers_line": (
            [
                f"""UPDATE bill_line_item SET line_id = ({other_line.format(one=one)}),
                    description = (SELECT p.name || ' - Line ' || l.phone_number FROM line l
                      JOIN plan p ON p.plan_id = l.plan_id WHERE l.line_id = ({other_line.format(one=one)})),
                    amount = (SELECT p.price_per_month FROM line l JOIN plan p ON p.plan_id = l.plan_id
                      WHERE l.line_id = ({other_line.format(one=one)}))
                    WHERE bill_id = ({one}) AND position = 0""",
                f"""UPDATE bill SET total_due = (SELECT round(sum(amount), 2) FROM bill_line_item
                    WHERE bill_id = ({one})) WHERE bill_id = ({one})""",
            ],
            {"bill-plan-charges", "plan-charge-line"},
            {
                "plan_charge_names_own_line_and_price",
                "generated_bill_charges_each_line_once",
                "line_item_reference_matches_description",
            },
        ),
        "line_list_position_gap": (
            [
                """UPDATE line SET customer_position = 9 WHERE line_id = (SELECT line_id FROM line
                   WHERE position >= 9 AND customer_position = 0 ORDER BY position LIMIT 1)"""
            ],
            {"customer-lines"},
            {"contiguous_list_positions"},
        ),
        "seed_customer_edited": (
            ["UPDATE customer SET email = 'changed@example.com' WHERE customer_id = 'C1001'"],
            {
                "table:customer",
                "customer-bills",
                "customer-lines",
                "customer-payment-methods",
                "coverage:customer-account-status",
            },
            {"seed_rows_present_unchanged"},
        ),
        "all_generated_lines_active": (
            [
                """UPDATE line SET status = 'Active', suspension_start_date = NULL
                   WHERE position >= 9"""
            ],
            {"coverage:line-status-by-plan"},
            set(),
        ),
        # No recipe rule expresses these native invariants.
        "second_draft_bill_for_a_customer": (
            [
                """UPDATE bill SET status = 'Draft' WHERE bill_id = (SELECT bill_id FROM bill
                   WHERE position >= 6 AND status = 'Issued' ORDER BY position LIMIT 1)"""
            ],
            # Caught only because the seed never has a Draft at that list position.
            {"coverage:bill-status-by-position"},
            {"at_most_one_draft_awaiting_overdue"},
        ),
        "contact_phone_equals_another_customers_line": (
            [
                f"""UPDATE customer SET phone_number = (SELECT phone_number FROM line
                   WHERE line_id = ({first_line})) WHERE customer_id = (SELECT customer_id FROM customer
                   WHERE position >= 4 AND customer_id != (SELECT customer_id FROM line
                   WHERE line_id = ({first_line})) ORDER BY position LIMIT 1)"""
            ],
            set(),
            {"phone_lookup_unambiguous"},
        ),
    }
    results = {}
    for name, (sql, product_expected, independent_expected) in cases.items():
        target = directory / f"{name}.sqlite"
        corrupt(clean, target, sql)
        audit = audit_expansion(environment, recipe, target)
        failed = failing_checks(audit)
        independent = invariants(target, seed_sqlite)
        independent_failed = {k for k, v in independent["checks"].items() if v["violations"]}
        fk = sqlite3.connect(target).execute("PRAGMA foreign_key_check").fetchall()
        results[name] = {
            "statements": sql,
            "foreign_keys_still_pass": not fk,
            "product_hard_pass": audit["hard_pass"],
            "product_failed_checks": failed,
            "product_expected": sorted(product_expected),
            "independent_failed_checks": sorted(independent_failed),
            "independent_expected": sorted(independent_expected),
            "known_gap": not product_expected,
            "as_expected": set(failed) == product_expected
            and audit["hard_pass"] == (not product_expected)
            and independent_failed == independent_expected,
        }
        target.unlink()
    return results


def coverage_table(report):
    return [
        {
            "id": b["id"],
            "policy": b["policy"],
            "passed": b["passed"],
            "categories": [
                {
                    k: c.get(k)
                    for k in (
                        "category",
                        "seed_count",
                        "expected_count",
                        "observed_count",
                        "allowed_deviation",
                        "passed",
                    )
                }
                for c in b["categories"]
            ],
        }
        for b in report["coverage"]["behaviors"]
    ]


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    receipt = {
        "release": RELEASE,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "prior_projection": {
            "path": PRIOR_PROJECTION,
            "label": "November 18 telecom SQLite projection (historical, preserved, never loaded natively)",
            "why_superseded": "Its minimal schema dropped native fields and its expanded-% identifiers broke native prefix routing.",
        },
        "inputs": {
            "native_seed": str(SEED_TOML.relative_to(ROOT)),
            "native_seed_sha256": sha256(SEED_TOML),
            "recipe": str(RECIPE.relative_to(ROOT)),
            "recipe_sha256": sha256(RECIPE),
        },
    }
    native = tomllib.loads(SEED_TOML.read_text())
    seed_dir = OUT / "seed"
    if seed_dir.exists():
        shutil.rmtree(seed_dir)
    seed_dir.mkdir()
    seed_sqlite = seed_dir / "telecom.sqlite"
    native_to_sqlite(native, seed_sqlite)
    exported = sqlite_to_native(seed_sqlite)
    again = seed_dir / "again.sqlite"
    native_to_sqlite(exported, again)
    save(seed_dir / "seed-native.json", normalize(native))
    receipt["seed_round_trip"] = {
        "native_to_sqlite_to_native_equal": exported == normalize(native),
        "sqlite_to_native_to_sqlite_rows_equal": table_rows(again) == table_rows(seed_sqlite),
        "row_counts": {t: len(r) for t, r in table_rows(seed_sqlite).items()},
        "sqlite_sha256": sha256(seed_sqlite),
    }
    again.unlink()
    environment = OUT / "environment"
    if environment.exists():
        shutil.rmtree(environment)
    cli("import", seed_sqlite, environment, "--docs", POLICY)
    recipe = Recipe.model_validate_json(RECIPE.read_text())
    builds = []
    for index, seed in enumerate(SEEDS):
        variant = recipe.model_copy(update={"seed": seed})
        target = OUT / f"builds/seed-{seed}"
        if target.exists():
            shutil.rmtree(target)
        started = time.monotonic()
        result = build(environment, variant, target, allow_model=False)
        seconds = round(time.monotonic() - started, 3)
        folder = target / result["id"]
        clean = folder / "clean.sqlite"
        report = result["report"]
        audit = audit_expansion(environment, variant, clean)
        expanded_native = folder / "expanded-native.json"
        state = sqlite_to_native(clean)
        save(expanded_native, state)
        back = folder / "reimported.sqlite"
        native_to_sqlite(state, back)
        lossless = table_rows(back) == table_rows(clean)
        back.unlink()
        independent = invariants(clean, seed_sqlite)
        worker = native_worker(
            seed_dir / "seed-native.json", expanded_native, folder / "native-receipt.json"
        )
        entry = {
            "seed": seed,
            "build_id": result["id"],
            "build_seconds": seconds,
            "resolved_target_counts": report["resolved_target_counts"],
            "rejected_bundles": sum(b["rejected"] for b in report["bundles"]),
            "product_audit_hard_pass": audit["hard_pass"],
            "coverage_passed": report["coverage"]["passed"],
            "coverage": coverage_table(report),
            "joined_checks": {
                c["id"]: c["passed"]
                for c in report["joined_audit"]["owned_children"]
                + report["joined_audit"]["eligible_references"]
                + report["joined_audit"]["derived_fields"]
            },
            "expanded_sqlite_native_round_trip_lossless": lossless,
            "independent": independent,
            "native": {
                k: worker.get(k)
                for k in (
                    "passed",
                    "exit_code",
                    "seconds",
                    "reads",
                    "checks",
                    "operations",
                    "subjects",
                    "generated_records",
                    "failures",
                    "stderr_tail",
                )
                if k in worker
            },
            "clean_sha256": sha256(clean),
        }
        if index == 0:
            corruption_dir = OUT / "corruptions"
            corruption_dir.mkdir(exist_ok=True)
            entry["corruptions"] = corruption_suite(
                environment, variant, clean, seed_sqlite, corruption_dir
            )
            samples = sqlite3.connect(f"file:{clean}?mode=ro", uri=True)
            samples.row_factory = sqlite3.Row
            customer = dict(
                samples.execute(
                    "SELECT * FROM customer WHERE customer_id = ?",
                    (worker["subjects"]["three_bill_customer"],),
                ).fetchone()
            )
            entry["example"] = {
                "customer": customer,
                "lines": [
                    dict(r)
                    for r in samples.execute(
                        "SELECT * FROM line WHERE customer_id = ? ORDER BY customer_position",
                        (customer["customer_id"],),
                    )
                ],
                "bills": [
                    dict(r)
                    for r in samples.execute(
                        "SELECT * FROM bill WHERE customer_id = ? ORDER BY customer_position",
                        (customer["customer_id"],),
                    )
                ],
                "items": [
                    dict(r)
                    for r in samples.execute(
                        """SELECT i.* FROM bill_line_item i JOIN bill b ON b.bill_id = i.bill_id
                       WHERE b.customer_id = ? ORDER BY b.customer_position, i.position""",
                        (customer["customer_id"],),
                    )
                ],
                "native_customer": next(
                    c for c in state["customers"] if c["customer_id"] == customer["customer_id"]
                ),
            }
            samples.close()
        builds.append(entry)
        print(
            json.dumps(
                {
                    k: entry[k]
                    for k in (
                        "seed",
                        "build_seconds",
                        "product_audit_hard_pass",
                        "coverage_passed",
                        "expanded_sqlite_native_round_trip_lossless",
                    )
                }
                | {"independent": independent["passed"], "native": worker.get("passed")}
            ),
            flush=True,
        )
    receipt["builds"] = builds
    receipt["passed"] = (
        all(
            receipt["seed_round_trip"][k]
            for k in ("native_to_sqlite_to_native_equal", "sqlite_to_native_to_sqlite_rows_equal")
        )
        and all(
            b["product_audit_hard_pass"]
            and b["coverage_passed"]
            and b["expanded_sqlite_native_round_trip_lossless"]
            and b["independent"]["passed"]
            and b["native"].get("passed")
            for b in builds
        )
        and all(c["as_expected"] for c in builds[0]["corruptions"].values())
    )
    save(OUT / "acceptance.json", receipt)
    print("passed", receipt["passed"])
    return 0 if receipt["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
