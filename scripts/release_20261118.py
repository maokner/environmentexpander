"""Bounded reproducible release, retaining native retail and reviewed SQLite projections."""

import argparse
import json
import shutil
import sqlite3
import subprocess
import time
from collections import Counter
from pathlib import Path

from expander.customer_identity import customer_quality
from expander.retail_generation import generate_retail
from expander.snapshots import publish
from expander.tau_expansion import audit, components, digest, save
from scripts.verify_sqlite_bundles import fixture_specs, probe

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "runs/release-20261118"
CHECKOUT = ROOT / "runs/tau2-upstream"
FIXTURES = ROOT / "runs/dataset-audit-IMGuNesM"


def retail():
    start = time.perf_counter()
    target = OUT / "retail"
    target.mkdir(parents=True, exist_ok=True)
    original = json.loads((CHECKOUT / "data/tau2/domains/retail/db.json").read_text())
    expanded = original
    first = sorted({u["name"]["first_name"] for u in original["users"].values()})
    last = sorted({u["name"]["last_name"] for u in original["users"].values()})
    vocabulary = {
        "first_names": first,
        "last_names": last + [a + "-" + b for a in last for b in last if a != b],
    }
    save(target / "name-vocabulary.json", vocabulary)
    rounds = []
    for i in range(4):
        seed = 20261118 + i
        keys = [f"release_{seed}_{j:06d}" for j in range(len(expanded["users"]))]
        expanded, generation = generate_retail(
            expanded,
            keys,
            seed,
            payment_sources=("credit_card", "paypal"),
            name_vocabulary=vocabulary,
            unique_baskets=False,
        )
        rounds.append({"seed": seed, "customers_added": len(keys), "generation": generation})
        print("retail round", i, {k: len(v) for k, v in expanded.items()}, flush=True)
    additions = {
        t: {k: v for k, v in rows.items() if k not in original[t]} for t, rows in expanded.items()
    }
    model, toolkit = components("retail", CHECKOUT)
    checked = model.model_validate(expanded)
    validation = audit(original, additions, "retail", unique_baskets=False)
    quality = customer_quality(original, additions)
    assert validation["passed"], validation
    assert quality["passed"], quality
    revision = subprocess.check_output(
        ["git", "-C", str(CHECKOUT), "rev-parse", "HEAD"], text=True
    ).strip()
    report = {
        "domain": "retail",
        "unique_baskets": False,
        "source_revision": revision,
        "source_repository": "https://github.com/sierra-research/tau2-bench",
        "original_hash": digest(original),
        "additions_hash": digest(additions),
        "expanded_hash": digest(expanded),
        "counts_added": {t: len(r) for t, r in additions.items()},
        "validation": validation,
        "customer_quality": quality,
        "rounds": rounds,
        "seconds": time.perf_counter() - start,
        "model_calls": 0,
        "tokens": 0,
        "status": "candidate",
        "training_ready": False,
    }
    for name, value in [
        ("original", original),
        ("additions", additions),
        ("expanded", expanded),
        ("report", report),
        ("tools", [t.openai_schema for t in toolkit(checked).get_tools().values()]),
    ]:
        save(target / f"{name}.json", value)
    shutil.copyfile(CHECKOUT / "LICENSE", target / "source-license.txt")
    shutil.copyfile(CHECKOUT / "data/tau2/domains/retail/policy.md", target / "policy.md")
    publish(target, target / "snapshot", CHECKOUT)
    # Relational, queryable projection, while full native state stays in expanded.json.
    with sqlite3.connect(target / "retail.sqlite") as db:
        db.executescript(
            "CREATE TABLE users(user_id TEXT PRIMARY KEY, email TEXT UNIQUE, data TEXT CHECK(json_valid(data))); CREATE TABLE products(product_id TEXT PRIMARY KEY,data TEXT CHECK(json_valid(data))); CREATE TABLE orders(order_id TEXT PRIMARY KEY,user_id TEXT REFERENCES users(user_id),status TEXT,data TEXT CHECK(json_valid(data)));"
        )
        db.executemany(
            "INSERT INTO users VALUES (?,?,?)",
            [(k, v["email"], json.dumps(v)) for k, v in expanded["users"].items()],
        )
        db.executemany(
            "INSERT INTO products VALUES (?,?)",
            [(k, json.dumps(v)) for k, v in expanded["products"].items()],
        )
        db.executemany(
            "INSERT INTO orders VALUES (?,?,?,?)",
            [(k, v["user_id"], v["status"], json.dumps(v)) for k, v in expanded["orders"].items()],
        )
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        checks = {
            "wrong_item_price": db.execute(
                "SELECT count(*) FROM orders o,json_each(o.data,'$.items') i JOIN products p ON p.product_id=json_extract(i.value,'$.product_id') WHERE json_extract(i.value,'$.price') != json_extract(p.data,'$.variants.\"'||json_extract(i.value,'$.item_id')||'\".price')"
            ).fetchone()[0]
        }
        assert not any(checks.values()), checks
    samples = [
        {"user": expanded["users"][o["user_id"]], "order": o}
        for o in list(additions["orders"].values())[:20]
    ]
    save(target / "sample-20.json", samples)
    save(
        target / "coverage.json",
        {
            "statuses": dict(Counter(o["status"] for o in additions["orders"].values())),
            "products_used": len(
                {i["product_id"] for o in additions["orders"].values() for i in o["items"]}
            ),
            "catalog_products": len(expanded["products"]),
            "independent_sql_violations": checks,
            "field_coverage": {
                t: sorted({f for row in rows.values() for f in row})
                for t, rows in additions.items()
            },
            "relationships_checked": [
                "user.orders <-> order.user_id",
                "item -> product variant and catalog price",
                "payment -> owning user method",
                "payment/refund -> status and order total",
                "fulfillment -> ordered items",
            ],
            "limits": "Seed geography and catalog reused. Candidate data, no solver quality or training evaluation.",
        },
    )
    verify_native(target, expanded, additions, model, toolkit)
    return report


def verify_native(target, expanded, additions, model, toolkit):
    # Native operation for every generated order and customer, plus actual state mutation/reset.
    tools = toolkit(model.model_validate(expanded))
    for oid in additions["orders"]:
        assert tools.get_order_details(oid).order_id == oid
    for uid in additions["users"]:
        assert tools.get_user_details(uid).user_id == uid
    oid = next(k for k, o in additions["orders"].items() if o["status"] == "pending")
    before = tools.get_order_details(oid).model_dump(mode="json")
    result = tools.cancel_pending_order(oid, "ordered by mistake").model_dump(mode="json")
    after = tools.get_order_details(oid).model_dump(mode="json")
    assert after["status"] in {"canceled", "cancelled"}
    fresh = toolkit(model.model_validate(expanded))
    assert fresh.get_order_details(oid).model_dump(mode="json") == before
    save(
        target / "native-verification.json",
        {
            "get_order_details": len(additions["orders"]),
            "get_user_details": len(additions["users"]),
            "operation": {
                "method": "cancel_pending_order",
                "arguments": {"order_id": oid, "reason": "ordered by mistake"},
                "before": before,
                "result": result,
                "after": after,
            },
            "fresh_state_reset": True,
        },
    )


def projections():
    dest = OUT / "projections"
    dest.mkdir()
    receipts = {}
    for spec in fixture_specs(FIXTURES):
        spec["budgets"] = {k: v * 50 for k, v in spec["budgets"].items()}
        start = time.perf_counter()
        receipts[spec["name"]] = probe(FIXTURES, dest, spec)
        receipts[spec["name"]]["seconds"] = time.perf_counter() - start
        print("projection", spec["name"], receipts[spec["name"]], flush=True)
        save(dest / "verification.json", receipts)
    return receipts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUT)
    parser.add_argument("--checkout", type=Path, default=CHECKOUT)
    parser.add_argument("--fixtures", type=Path, default=FIXTURES)
    args = parser.parse_args()
    OUT, CHECKOUT, FIXTURES = (
        args.output.resolve(),
        args.checkout.resolve(),
        args.fixtures.resolve(),
    )
    OUT.mkdir(exist_ok=True)
    if not (OUT / "retail/snapshot/manifest.json").exists():
        save(OUT / "retail-receipt.json", retail())
    else:
        target = OUT / "retail"
        model, toolkit = components("retail", CHECKOUT)
        verify_native(
            target,
            json.loads((target / "expanded.json").read_text()),
            json.loads((target / "additions.json").read_text()),
            model,
            toolkit,
        )
    projections()
