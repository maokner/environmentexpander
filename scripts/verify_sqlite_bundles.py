"""Run the SQLite bundle acceptance probes against the three saved audit fixtures."""

import argparse
import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path


def cli(*args, status=0):
    result = subprocess.run(
        [sys.executable, "-m", "expander.cli", *map(str, args)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != status:
        raise RuntimeError(result.stderr or result.stdout)
    return result.stdout if status in (0, 1) else result.stderr


def configure(recipe, budgets, owned, references, overrides, context=None):
    entities = {entity["table"]: entity for entity in recipe["entities"]}
    for table, values in (context or {}).items():
        entities[table]["context"] = values
    for table, count in budgets.items():
        entities[table]["target_count"] += count
    for rule in owned:
        for field in rule["fields"] | rule.get("copied_fields", {}):
            entities[rule["child"]]["generators"][field] = {"kind": "bound"}
        for total in rule.get("totals", []):
            entities[rule["parent"]]["generators"][total["field"]] = {"kind": "bound"}
    for rule in references:
        for field in rule["fields"]:
            entities[rule["table"]]["generators"][field] = {"kind": "bound"}
    for (table, field), settings in overrides.items():
        entities[table]["generators"][field].update(settings)
    recipe["owned_children"] = owned
    recipe["eligible_references"] = references


def ownership(id_, parent, child, fields, count, total=None, coverage=None):
    return {
        "id": id_,
        "parent": parent,
        "child": child,
        "fields": fields,
        "source": "schema",
        "evidence": "Declared SQLite foreign key",
        "confirmed": True,
        "count": count,
        "totals": [total] if total else [],
        "coverage": coverage or [],
    }


def reference(id_, table, target, fields, scope, evidence):
    return {
        "id": id_,
        "table": table,
        "target_table": target,
        "fields": fields,
        "scope": scope,
        "source": "manual",
        "evidence": evidence,
        "confirmed": True,
    }


def total(field, *factors):
    return {"field": field, "factors": factors, "precision": 2, "rounding": "half_up"}


def fixture_specs(root):
    with sqlite3.connect(root / "chinook.sqlite") as db:
        seed_invoice = db.execute("SELECT max(InvoiceId) FROM Invoice").fetchone()[0]
        seed_line = db.execute("SELECT max(InvoiceLineId) FROM InvoiceLine").fetchone()[0]
    chinook_checks = {
        "wrong_total": f"""
            SELECT count(*) FROM (
                SELECT i.InvoiceId FROM Invoice i LEFT JOIN InvoiceLine l USING (InvoiceId)
                WHERE i.InvoiceId > {seed_invoice} OR l.InvoiceLineId > {seed_line}
                GROUP BY i.InvoiceId HAVING i.Total != round(coalesce(sum(l.UnitPrice*l.Quantity),0),2)
            )
        """,
        "affected_seed": f"""
            SELECT count(*) FROM InvoiceLine
            WHERE InvoiceId <= {seed_invoice} AND InvoiceLineId > {seed_line}
        """,
        "wrong_price": f"""
            SELECT count(*) FROM InvoiceLine l JOIN Track t USING (TrackId)
            WHERE l.InvoiceLineId > {seed_line} AND l.UnitPrice != t.UnitPrice
        """,
    }
    yield {
        "name": "chinook",
        "file": "chinook.sqlite",
        # The seed has 7 invoices per customer and 5.44 lines per invoice; keep both.
        "budgets": {"Customer": 13, "Invoice": 100, "InvoiceLine": 544},
        "owned": [
            ownership(
                "invoice-lines",
                "Invoice",
                "InvoiceLine",
                {"InvoiceId": "InvoiceId"},
                {"minimum": 1, "maximum": 14, "evidence": "Observed lines per Chinook invoice"},
                total("Total", "UnitPrice", "Quantity"),
                [{"parent_fields": ["BillingCountry"], "child_fields": ["UnitPrice"]}],
            )
        ],
        "refs": [
            reference(
                "track-price",
                "InvoiceLine",
                "Track",
                {"TrackId": "TrackId", "UnitPrice": "UnitPrice"},
                "seed",
                "New lines in this probe use the reference track's catalog price",
            )
            | {
                # Seed invoices never repeat a track and list tracks in catalog order. Half
                # of their consecutive lines come from the same album, 60% of invoices keep
                # to one genre and 91% to one media type, so videos cluster.
                "basket_by": ["InvoiceId"],
                "distinct_in_basket": True,
                "affinity": [
                    {"field": "AlbumId", "share": 0.65},
                    {"field": "GenreId", "share": 0.55},
                    {"field": "MediaTypeId", "share": 0.8},
                ],
                "sort_in_basket": True,
                # A mild skew, so some tracks sell more than others.
                "popularity": 0.5,
            }
        ],
        "overrides": {},
        "child_counts": {
            "invoice-lines": f"""
                SELECT count(l.InvoiceLineId) AS n
                FROM Invoice i LEFT JOIN InvoiceLine l USING (InvoiceId)
                WHERE i.InvoiceId > {seed_invoice} GROUP BY i.InvoiceId
            """,
        },
        "checks": chinook_checks,
        "corruptions": {
            "wrong_total": f"UPDATE Invoice SET Total=Total+1 WHERE InvoiceId={seed_invoice + 1}",
            "affected_seed": f"UPDATE InvoiceLine SET InvoiceId={seed_invoice} WHERE InvoiceLineId={seed_line + 1}",
            "wrong_price": f"UPDATE InvoiceLine SET UnitPrice=UnitPrice+1 WHERE InvoiceLineId={seed_line + 1}",
        },
    }
    yield {
        "name": "telecom",
        "file": "telecom-minimal.sqlite",
        "budgets": {"customer": 20, "bill": 20, "bill_item": 50, "device": 30, "line": 30},
        "owned": [
            ownership(
                "bill-items",
                "bill",
                "bill_item",
                {"bill_id": "id"},
                {
                    "minimum": 0,
                    "maximum": 4,
                    "weights": {0: 1, 1: 2, 2: 2, 3: 2, 4: 3},
                    "evidence": "Reviewed probe weights for sparse projection, including empty bills",
                },
                total("total", "amount"),
                [{"parent_fields": ["status"]}],
            ),
            ownership(
                "assigned-device",
                "device",
                "line",
                {"device_id": "id"},
                {
                    "minimum": 1,
                    "maximum": 1,
                    "evidence": "Probe policy: dedicate one device to each new line",
                },
            ),
        ],
        "refs": [],
        "overrides": {("bill", "customer_id"): {"reference_scope": "generated"}},
        "child_counts": {
            "bill-items": """
                SELECT count(i.id) AS n FROM bill b LEFT JOIN bill_item i ON i.bill_id=b.id
                WHERE b.rowid > 6 GROUP BY b.id
            """,
            "assigned-device": """
                SELECT count(l.id) AS n FROM device d LEFT JOIN line l ON l.device_id=d.id
                WHERE d.rowid > 9 GROUP BY d.id
            """,
        },
        "checks": {
            "wrong_total": """
                SELECT count(*) FROM (
                    SELECT b.id FROM bill b LEFT JOIN bill_item i ON i.bill_id=b.id
                    GROUP BY b.id HAVING b.total != round(coalesce(sum(i.amount),0),2)
                )
            """,
            "affected_seed": """
                SELECT count(*) FROM bill_item i JOIN bill b ON b.id = i.bill_id
                WHERE i.id > 12 AND b.rowid <= 6
            """,
            "reused_device": """
                SELECT count(*) FROM line l JOIN device d ON d.id = l.device_id
                WHERE l.rowid > 9 AND d.rowid <= 9
            """,
        },
        "corruptions": {
            "wrong_total": """
                UPDATE bill SET total=total+1 WHERE rowid=7
            """,
            "affected_seed": "UPDATE bill_item SET bill_id='B1001' WHERE id=13",
            "reused_device": """
                UPDATE line SET device_id=(SELECT id FROM device WHERE rowid=1) WHERE rowid=10
            """,
        },
    }
    tiers = {
        "gold": 7,
        "eco": 7,
        "silver": 5,
        "crypto": 4,
        "bsilver": 3,
        "bgold": 2,
        "plat": 2,
        "bplat": 2,
        "green": 2,
        "bronze": 1,
        "szoom": 1,
        "bbronze": 1,
        "diamond": 1,
    }
    months = [f"2025{m:02d}" for m in range(5, 11)]
    yield {
        "name": "banking",
        "file": "bank-ownership-projection.sqlite",
        # New people own as many cards as seed people do, and a card with statements has six.
        "budgets": {"person": 20, "account": 19, "payment": 9},
        "owned": [
            ownership(
                "person-accounts",
                "person",
                "account",
                {"owner_id": "id"},
                {
                    "minimum": 0,
                    "maximum": 4,
                    "weights": {0: 22, 1: 6, 2: 6, 4: 5},
                    "evidence": "Cards per seed person: 22 none, 6 one, 6 two, 5 four",
                },
            ),
            ownership(
                "account-payments",
                "account",
                "payment",
                {"account_id": "id"},
                {
                    "minimum": 0,
                    "maximum": 6,
                    "weights": {0: 35, 6: 3},
                    "evidence": "Seed cards have no statement payments or six monthly ones",
                },
            )
            | {"copied_fields": {"owner_id": "owner_id"}, "position_field": "month_index"},
        ],
        "refs": [],
        "context": {
            "account": {
                "tier": {"kind": "choice", "values": list(tiers), "weights": list(tiers.values())}
            },
            "payment": {
                "month_index": {"kind": "bound"},
                "month": {
                    "kind": "conditional",
                    "inputs": ["month_index"],
                    "values": months,
                    "weights": [1] * len(months),
                    "cases": [
                        {"when": {"month_index": i}, "weights": [int(i == j) for j in range(6)]}
                        for i in range(6)
                    ],
                },
            },
        },
        "overrides": {
            # Seed IDs carry their meaning: cc_<owner>_<tier> and pay_<owner>_<tier>_<month>.
            ("account", "id"): {
                "kind": "derived",
                "operation": "format",
                "inputs": ["owner_id", "tier"],
                "template": "cc_{owner_id}_{tier}",
            },
            ("payment", "id"): {
                "kind": "derived",
                "operation": "format",
                "inputs": ["owner_id", "account_id", "month"],
                "template": "pay_{owner_id}_{account_id|last_segment}_{month}",
            },
        },
        "child_counts": {
            "person-accounts": """
                SELECT count(a.id) AS n FROM person p LEFT JOIN account a ON a.owner_id = p.id
                WHERE p.rowid > 39 GROUP BY p.id
            """,
            "account-payments": """
                SELECT count(y.id) AS n FROM account a LEFT JOIN payment y ON y.account_id = a.id
                WHERE a.rowid > 38 GROUP BY a.id
            """,
        },
        # Payment IDs use a month from the child position, which the audit cannot recompute
        # from stored rows, so only the independent SQL checks them.
        "checks": {
            "wrong_owner": """
                SELECT count(*) FROM payment p JOIN account a ON a.id=p.account_id
                WHERE p.owner_id != a.owner_id
            """,
            "wrong_id": """
                SELECT count(*) FROM payment p JOIN account a ON a.id = p.account_id
                WHERE p.rowid > 18 AND p.id NOT LIKE 'pay_' || substr(a.id, 4) || '_2025%'
            """,
        },
        "corruptions": {
            "wrong_owner": """
                UPDATE payment SET owner_id=(SELECT min(id) FROM person WHERE id != payment.owner_id)
                WHERE rowid=19
            """,
        },
    }


def probe(root, destination, spec):
    source = root / spec["file"]
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    target = destination / spec["name"]
    target.mkdir()
    environment = target / "environment"
    recipe_file = environment / "recipe.json"
    cli("import", source, environment)
    recipe = json.loads(recipe_file.read_text())
    configure(
        recipe, spec["budgets"], spec["owned"], spec["refs"], spec["overrides"], spec.get("context")
    )
    recipe_file.write_text(json.dumps(recipe, indent=2) + "\n")
    builds = target / "builds"
    build = json.loads(cli("build", environment, recipe_file, "--no-model", "--output", builds))
    clean = builds / build["id"] / "clean.sqlite"
    child_counts = {}
    schema = "SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY name"
    with sqlite3.connect(clean) as db, sqlite3.connect(source) as original:
        assert db.execute(schema).fetchall() == original.execute(schema).fetchall()
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        counts = {name: db.execute(sql).fetchone()[0] for name, sql in spec["checks"].items()}
        assert not any(counts.values()), counts
        for name, sql in spec["child_counts"].items():
            rows = db.execute(
                f"SELECT n, count(*) FROM ({sql}) AS allocations GROUP BY n ORDER BY n"
            ).fetchall()
            child_counts[name] = {str(n): count for n, count in rows}
        for table, added in spec["budgets"].items():
            quoted = '"' + table.replace('"', '""') + '"'
            sql = f"SELECT count(*) FROM {quoted}"
            assert db.execute(sql).fetchone()[0] - original.execute(sql).fetchone()[0] == added
    assert child_counts == {
        check["id"]: check["generated_child_counts"]
        for check in build["report"]["joined_audit"]["owned_children"]
    }
    assert json.loads(cli("audit", environment, recipe_file, clean))["hard_pass"]
    corruptions = {}
    for name, edit in spec["corruptions"].items():
        corrupt = target / f"{name}.sqlite"
        shutil.copyfile(clean, corrupt)
        with sqlite3.connect(corrupt) as db:
            db.execute(edit)
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
            corruptions[name] = db.execute(spec["checks"][name]).fetchone()[0]
        assert corruptions[name] > 0
        audit = json.loads(cli("audit", environment, recipe_file, corrupt, status=1))
        assert not audit["joined"]["hard_pass"]
        (target / f"{name}-audit.json").write_text(json.dumps(audit, indent=2) + "\n")
    assert hashlib.sha256(source.read_bytes()).hexdigest() == source_hash
    return {
        "source_sha256": source_hash,
        "build": str(clean),
        "added": spec["budgets"],
        "independent_sql_violations": counts,
        "deliberate_corruptions_detected": corruptions,
        "independent_sql_child_counts": child_counts,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "audit_fixtures", type=Path, help="Directory containing the three audited databases"
    )
    parser.add_argument(
        "destination", type=Path, help="New directory for build and corruption receipts"
    )
    args = parser.parse_args()
    args.destination.mkdir(parents=True)
    receipts = {
        spec["name"]: probe(args.audit_fixtures, args.destination, spec)
        for spec in fixture_specs(args.audit_fixtures)
    }
    (args.destination / "verification.json").write_text(json.dumps(receipts, indent=2) + "\n")
    print(json.dumps(receipts, indent=2))


if __name__ == "__main__":
    main()
