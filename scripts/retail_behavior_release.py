"""Behavioral coverage acceptance for tau2 retail: the pinned release and a corrected candidate.

Run with the pinned tau2 worker interpreter, which also has this project installed:

    runs/tau2-venv/bin/python scripts/retail_behavior_release.py

The pinned November 18 release is read only and its file hashes are checked before and
after. Every corrected build samples customer histories from the pristine upstream seed.
Coverage counts are recomputed independently in SQL over a separate SQLite projection.
"""

import argparse
import copy
import hashlib
import json
import shutil
import sqlite3
import subprocess
import time
from collections import Counter
from pathlib import Path

from expander.coverage import category_key
from expander.customer_identity import customer_quality
from expander.retail_coverage import load_behaviors, retail_coverage
from expander.retail_generation import generate_retail
from expander.snapshots import publish
from expander.tau_expansion import audit, audit_order, components, digest, save

ROOT = Path(__file__).resolve().parents[1]
RECIPE = ROOT / "recipes/retail-release.json"
PINNED = ROOT / "runs/release-20261118/retail"
CHECKOUT = ROOT / "runs/tau2-upstream"
OUT = ROOT / "runs/retail-r2-20261118"
PINNED_FILES = ("original.json", "additions.json", "expanded.json", "report.json", "retail.sqlite")


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def vocabulary(original):
    first = sorted({u["name"]["first_name"] for u in original["users"].values()})
    last = sorted({u["name"]["last_name"] for u in original["users"].values()})
    return {
        "first_names": first,
        "last_names": last + [a + "-" + b for a in last for b in last if a != b],
    }


def split(original, expanded):
    return {
        t: {k: v for k, v in rows.items() if k not in original[t]} for t, rows in expanded.items()
    }


def seed_self_audit(original):
    """A hard acceptance rule that rejects the seed itself cannot be a valid rule."""
    result = {}
    for policy in ("pilot", "seed"):
        failures = Counter()
        for order in original["orders"].values():
            messages = []

            def check(condition, message, messages=messages):
                if not condition:
                    messages.append(message.split(":")[0])

            audit_order(
                order,
                original["users"][order["user_id"]],
                original,
                {"orders": {}},
                check,
                unique_baskets=False,
                policy=policy,
            )
            failures.update(set(messages))
        result[policy] = {
            "seed_orders_checked": len(original["orders"]),
            "seed_orders_rejected_by_rule": dict(failures),
            "passed": not failures,
        }
    return result


# Independent SQL recount. This deliberately does not import the Python feature extractors.

SHAPE = """CASE
  WHEN json_extract(o.data,'$.address') = json_extract(u.data,'$.address') THEN 'profile'
  WHEN json_extract(o.data,'$.address.state') != json_extract(u.data,'$.address.state') THEN 'other_state'
  WHEN json_extract(o.data,'$.address.city') != json_extract(u.data,'$.address.city') THEN 'same_state_other_city'
  ELSE 'same_city_other_street' END"""

# Each query returns (category as JSON, count) for one cohort.
QUERIES = {
    "alternate-shipping-address": f"SELECT json_quote({SHAPE}), count(*) FROM orders o JOIN users u USING(user_id) WHERE o.cohort=? GROUP BY 1",
    "payment-source-by-status": """
        SELECT json_array(o.status, json_extract(u.data, '$.payment_methods."' || json_extract(t.value,'$.payment_method_id') || '".source')), count(*)
        FROM orders o JOIN users u USING(user_id), json_each(o.data,'$.payment_history') t
        WHERE o.cohort=? AND json_extract(t.value,'$.transaction_type')='payment' GROUP BY 1""",
    "transaction-history-by-status": """
        SELECT json_array(o.status, (SELECT group_concat(json_extract(t.value,'$.transaction_type'), ',')
                                     FROM json_each(o.data,'$.payment_history') t)), count(*)
        FROM orders o WHERE o.cohort=? GROUP BY 1""",
    "items-per-order-by-status": "SELECT json_array(status, json_array_length(data,'$.items')), count(*) FROM orders WHERE cohort=? GROUP BY 1",
    "fulfillment-by-status": """
        SELECT json_array(status, json(CASE WHEN json_array_length(data,'$.fulfillments') > 0 THEN 'true' ELSE 'false' END)), count(*)
        FROM orders WHERE cohort=? GROUP BY 1""",
    "cancellation-reason": "SELECT json_quote(coalesce(json_extract(data,'$.cancel_reason'),'absent')), count(*) FROM orders WHERE cohort=? AND status='cancelled' GROUP BY 1",
    "orders-per-customer": "SELECT json_quote(json_array_length(data,'$.orders')), count(*) FROM users WHERE cohort=? GROUP BY 1",
    "alternate-address-customers": f"""
        SELECT json_quote(min(n, 2)), count(*) FROM (
          SELECT u.user_id, coalesce(sum(o.order_id IS NOT NULL AND {SHAPE} != 'profile'), 0) AS n
          FROM users u LEFT JOIN orders o USING(user_id) WHERE u.cohort=? GROUP BY u.user_id
        ) GROUP BY 1""",
    "split-shipments": """
        SELECT json_quote(CASE WHEN json_array_length(data,'$.fulfillments') > 1 THEN 'split' ELSE 'single' END), count(*)
        FROM orders WHERE cohort=? AND status IN ('processed','delivered')
          AND json_array_length(data,'$.items') >= 3 GROUP BY 1""",
}


def project(path, original, expanded):
    """A queryable projection; full native state stays in expanded.json."""
    path.unlink(missing_ok=True)
    with sqlite3.connect(path) as db:
        db.executescript(
            """
            CREATE TABLE users(user_id TEXT PRIMARY KEY, cohort TEXT NOT NULL CHECK(cohort IN ('seed','generated')),
                               email TEXT UNIQUE, data TEXT NOT NULL CHECK(json_valid(data)));
            CREATE TABLE products(product_id TEXT PRIMARY KEY, data TEXT NOT NULL CHECK(json_valid(data)));
            CREATE TABLE orders(order_id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(user_id),
                                cohort TEXT NOT NULL CHECK(cohort IN ('seed','generated')), status TEXT NOT NULL,
                                data TEXT NOT NULL CHECK(json_valid(data)));
            """
        )

        def cohort(table, key):
            return "seed" if key in original[table] else "generated"

        db.executemany(
            "INSERT INTO users VALUES (?,?,?,?)",
            [
                (k, cohort("users", k), v["email"], json.dumps(v, sort_keys=True))
                for k, v in expanded["users"].items()
            ],
        )
        db.executemany(
            "INSERT INTO products VALUES (?,?)",
            [(k, json.dumps(v, sort_keys=True)) for k, v in expanded["products"].items()],
        )
        db.executemany(
            "INSERT INTO orders VALUES (?,?,?,?,?)",
            [
                (k, v["user_id"], cohort("orders", k), v["status"], json.dumps(v, sort_keys=True))
                for k, v in expanded["orders"].items()
            ],
        )
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def independent_counts(path):
    counts = {}
    with sqlite3.connect(path) as db:
        for behavior, query in QUERIES.items():
            counts[behavior] = {
                cohort: {
                    category_key(json.loads(category)): n
                    for category, n in db.execute(query, (cohort,))
                }
                for cohort in ("seed", "generated")
            }
    return counts


def compare(coverage, sql):
    """Python feature counts must equal the independent SQL counts, category by category."""
    results = {}
    for behavior in coverage["behaviors"]:
        if behavior["id"] not in sql:
            continue
        python = {
            "seed": {
                category_key(r["category"]): r["seed_count"]
                for r in behavior["categories"]
                if r["seed_count"]
            },
            "generated": {
                category_key(r["category"]): r["observed_count"]
                for r in behavior["categories"]
                if r["observed_count"]
            },
        }
        results[behavior["id"]] = {
            "agree": python == sql[behavior["id"]],
            "python": python,
            "sql": sql[behavior["id"]],
        }
    return results


def pinned_release(behaviors, out):
    hashes = {name: sha256(PINNED / name) for name in PINNED_FILES}
    original = json.loads((PINNED / "original.json").read_text())
    additions = json.loads((PINNED / "additions.json").read_text())
    expanded = json.loads((PINNED / "expanded.json").read_text())
    coverage = retail_coverage(original, additions, behaviors)
    projection = out / "pinned-projection.sqlite"
    project(projection, original, expanded)
    sql = independent_counts(projection)
    projection.unlink()
    return original, {
        "release": "environmentexpander-20261118 (pinned, unchanged)",
        "file_sha256": hashes,
        "coverage": coverage,
        "independent_sql": compare(coverage, sql),
    }


def build(original, behaviors, seed, customers, generation):
    start = time.perf_counter()
    keys = [f"r2_{seed}_{i:06d}" for i in range(customers)]
    expanded, manifest = generate_retail(
        original,
        keys,
        seed,
        payment_sources=generation["payment_sources"],
        name_vocabulary=vocabulary(original),
        unique_baskets=generation["unique_baskets"],
        reference=original,
        split_shipment_rate=generation["split_shipment_rate"],
    )
    seconds = time.perf_counter() - start
    additions = split(original, expanded)
    validation = audit(original, additions, "retail", unique_baskets=False, policy="seed")
    pilot = audit(original, additions, "retail", unique_baskets=False, policy="pilot")
    quality = customer_quality(original, additions)
    coverage = retail_coverage(original, additions, behaviors)
    return (
        expanded,
        additions,
        manifest,
        {
            "seed": seed,
            "customers_added": len(additions["users"]),
            "orders_added": len(additions["orders"]),
            "generation_seconds": round(seconds, 3),
            "audit_seed_policy": {
                "passed": validation["passed"],
                "errors": validation["errors"][:20],
            },
            "audit_pilot_policy": {
                "passed": pilot["passed"],
                "error_count": len(pilot["errors"]),
                "error_kinds": dict(Counter(e.split(":")[0] for e in pilot["errors"])),
            },
            "customer_quality_passed": quality["passed"],
            "coverage_passed": coverage["passed"],
            "coverage_failed": coverage["failed"],
            "coverage": coverage,
        },
    )


def examples(original, additions):
    users = additions["users"]
    orders = list(additions["orders"].values())

    def source(order):
        method = order["payment_history"][0]["payment_method_id"]
        return users[order["user_id"]]["payment_methods"][method]["source"]

    picks = {
        "alternate_shipping_other_state": next(
            o for o in orders if o["address"]["state"] != users[o["user_id"]]["address"]["state"]
        ),
        "alternate_shipping_same_city": next(
            o
            for o in orders
            if o["address"] != users[o["user_id"]]["address"]
            and o["address"]["city"] == users[o["user_id"]]["address"]["city"]
        ),
        "gift_card_cancelled_refund": next(
            o for o in orders if o["status"] == "cancelled" and source(o) == "gift_card"
        ),
        "split_shipment": next(o for o in orders if len(o["fulfillments"]) > 1),
        "five_item_processed": next(
            o for o in orders if o["status"] == "processed" and len(o["items"]) == 5
        ),
    }
    return {
        name: {"order": order, "customer": users[order["user_id"]]} for name, order in picks.items()
    }


def native_operations(expanded, additions):
    model, toolkit = components("retail", CHECKOUT)
    tools = toolkit(model.model_validate(expanded))
    for oid in additions["orders"]:
        assert tools.get_order_details(oid).order_id == oid
    for uid in additions["users"]:
        assert tools.get_user_details(uid).user_id == uid
    users = additions["users"]

    def source(order):
        method = order["payment_history"][0]["payment_method_id"]
        return users[order["user_id"]]["payment_methods"][method]["source"]

    def dump(value):
        return value.model_dump(mode="json")

    operations = []
    pending_gift = next(
        o
        for o in additions["orders"].values()
        if o["status"] == "pending" and source(o) == "gift_card"
    )
    card = pending_gift["payment_history"][0]["payment_method_id"]
    user = tools.get_user_details(pending_gift["user_id"])
    balance_before = user.payment_methods[card].balance
    after = dump(tools.cancel_pending_order(pending_gift["order_id"], "no longer needed"))
    balance_after = tools.get_user_details(pending_gift["user_id"]).payment_methods[card].balance
    assert after["status"] == "cancelled"
    assert after["payment_history"][-1]["transaction_type"] == "refund"
    assert round(balance_after - balance_before, 2) == pending_gift["payment_history"][0]["amount"]
    operations.append(
        {
            "method": "cancel_pending_order",
            "record": "generated pending order paid by gift card",
            "arguments": {"order_id": pending_gift["order_id"], "reason": "no longer needed"},
            "gift_card_balance_before": balance_before,
            "gift_card_balance_after": balance_after,
            "result_status": after["status"],
            "refund": after["payment_history"][-1],
        }
    )
    pending_alt = next(
        o
        for o in additions["orders"].values()
        if o["status"] == "pending" and o["address"] != users[o["user_id"]]["address"]
    )
    shown = dump(tools.get_order_details(pending_alt["order_id"]))["address"]
    assert shown == pending_alt["address"] != users[pending_alt["user_id"]]["address"]
    home = users[pending_alt["user_id"]]["address"]
    changed = dump(tools.modify_pending_order_address(pending_alt["order_id"], **home))
    assert changed["address"] == home
    operations.append(
        {
            "method": "modify_pending_order_address",
            "record": "generated pending order shipping to an alternate address",
            "address_before": shown,
            "profile_address": home,
            "address_after": changed["address"],
        }
    )
    delivered_alt = next(
        o
        for o in additions["orders"].values()
        if o["status"] == "delivered" and o["address"] != users[o["user_id"]]["address"]
    )
    returned = dump(
        tools.return_delivered_order_items(
            delivered_alt["order_id"],
            [delivered_alt["items"][0]["item_id"]],
            delivered_alt["payment_history"][0]["payment_method_id"],
        )
    )
    assert returned["status"] == "return requested"
    operations.append(
        {
            "method": "return_delivered_order_items",
            "record": "generated delivered order that shipped to an alternate address",
            "arguments": {
                "order_id": delivered_alt["order_id"],
                "item_ids": [delivered_alt["items"][0]["item_id"]],
                "payment_method_id": delivered_alt["payment_history"][0]["payment_method_id"],
            },
            "result_status": returned["status"],
            "return_items": returned["return_items"],
        }
    )
    sample = next(iter(users.values()))
    found = tools.find_user_id_by_name_zip(
        sample["name"]["first_name"], sample["name"]["last_name"], sample["address"]["zip"]
    )
    assert found == sample["user_id"]
    fresh = toolkit(model.model_validate(expanded))
    for order in (pending_gift, pending_alt, delivered_alt):
        assert dump(fresh.get_order_details(order["order_id"])) == dump(
            model.model_validate(expanded).orders[order["order_id"]]
        )
    return {
        "get_order_details_on_every_generated_order": len(additions["orders"]),
        "get_user_details_on_every_generated_customer": len(additions["users"]),
        "find_user_id_by_name_zip": {"user_id": found},
        "state_changes": operations,
        "fresh_state_restores_changed_orders": True,
    }


def corruptions(original, additions, behaviors):
    """Targeted edits to a copy of the accepted additions; each must fail named behaviors."""
    users = additions["users"]

    def first(data, status):
        return next(o for o in data["orders"].values() if o["status"] == status)

    def ship_to_profile(data):
        for order in data["orders"].values():
            order["address"] = copy.deepcopy(users[order["user_id"]]["address"])

    def refund_elsewhere(data):
        first(data, "cancelled")["payment_history"][-1]["payment_method_id"] = "credit_card_0"

    def drop_fulfillment(data):
        first(data, "cancelled")["fulfillments"] = []

    def refund_delivered(data):
        order = first(data, "delivered")
        order["payment_history"].append(
            {**order["payment_history"][0], "transaction_type": "refund"}
        )

    edits = {
        "all_orders_ship_to_profile": (
            ship_to_profile,
            {"alternate-shipping-address", "alternate-address-customers", "rare-shipping-cases"},
        ),
        # The refund names a method outside the wallet, which also changes payment sources.
        "one_refund_to_another_method": (
            refund_elsewhere,
            {"refund-returns-payment", "payment-source-by-status"},
        ),
        "one_cancelled_order_loses_fulfillment": (drop_fulfillment, {"fulfillment-by-status"}),
        "one_refund_on_a_delivered_order": (
            refund_delivered,
            {"transaction-history-by-status", "refund-returns-payment"},
        ),
    }
    cases = {}
    for name, (edit, expected) in edits.items():
        edited = copy.deepcopy(additions)
        edit(edited)
        result = retail_coverage(original, edited, behaviors)
        assert set(result["failed"]) == expected, (name, result["failed"])
        cases[name] = {
            "failed_behaviors": result["failed"],
            "failures": {b["id"]: b["failures"] for b in result["behaviors"] if b["failures"]},
        }
    return cases


def publish_primary(out, original, expanded, additions, manifest, receipt, generation):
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
        "release": "retail-r2-20261118",
        "supersedes_behavior_of": "environmentexpander-20261118 retail (unchanged, still published)",
        "unique_baskets": generation["unique_baskets"],
        "audit_policy": "seed",
        "source_revision": revision,
        "source_repository": "https://github.com/sierra-research/tau2-bench",
        "original_hash": digest(original),
        "additions_hash": digest(additions),
        "expanded_hash": digest(expanded),
        "counts_added": {t: len(r) for t, r in additions.items()},
        "generation": manifest,
        "acceptance": {k: v for k, v in receipt.items() if k != "coverage"},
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
    project(target / "retail.sqlite", original, expanded)
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUT)
    args = parser.parse_args()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    behaviors, recipe = load_behaviors(RECIPE)
    generation = recipe["generation"]
    pristine = json.loads((CHECKOUT / "data/tau2/domains/retail/db.json").read_text())
    original, pinned = pinned_release(behaviors, out)
    assert digest(original) == digest(pristine), "Pinned release seed differs from upstream"
    print(
        "pinned coverage passed:",
        pinned["coverage"]["passed"],
        pinned["coverage"]["failed"],
        flush=True,
    )
    receipts = {
        "recipe": recipe,
        "recipe_sha256": sha256(RECIPE),
        "seed_self_audit": seed_self_audit(pristine),
        "pinned": pinned,
        "builds": [],
    }
    primary = None
    for seed in generation["seeds"]:
        before = digest(pristine)
        expanded, additions, manifest, receipt = build(
            copy.deepcopy(pristine), behaviors, seed, generation["customers"], generation
        )
        assert digest(pristine) == before
        projection = out / f"projection-{seed}.sqlite"
        project(projection, pristine, expanded)
        receipt["independent_sql"] = compare(receipt["coverage"], independent_counts(projection))
        projection.unlink()
        receipt["independent_sql_agrees"] = all(
            v["agree"] for v in receipt["independent_sql"].values()
        )
        print(
            "seed",
            seed,
            "coverage",
            receipt["coverage_passed"],
            receipt["coverage_failed"],
            "audit",
            receipt["audit_seed_policy"]["passed"],
            "sql",
            receipt["independent_sql_agrees"],
            flush=True,
        )
        if primary is None:
            primary = (expanded, additions, manifest, receipt)
        receipts["builds"].append(receipt)
    # One seed-sized cohort reproduces seed frequencies but holds each rare case only as
    # often as the seed does, so the release-scale minimums must reject it.
    *_, small = build(copy.deepcopy(pristine), behaviors, generation["seeds"][0], 500, generation)
    assert set(small["coverage_failed"]) == {"rare-shipping-cases", "rare-customer-histories"}
    receipts["negative_control_one_seed_sized_cohort"] = {
        k: v for k, v in small.items() if k != "coverage"
    } | {
        "failed_behaviors": {
            b["id"]: b["failures"] for b in small["coverage"]["behaviors"] if b["failures"]
        }
    }
    expanded, additions, manifest, receipt = primary
    target = publish_primary(out, pristine, expanded, additions, manifest, receipt, generation)
    receipts["coverage_corruptions"] = corruptions(pristine, additions, behaviors)
    receipts["native"] = native_operations(expanded, additions)
    receipts["examples"] = examples(pristine, additions)
    receipts["published"] = {
        "directory": "runs/retail-r2-20261118/retail",
        "snapshot_manifest": json.loads((target / "snapshot/manifest.json").read_text()),
        "files_sha256": {p.name: sha256(p) for p in sorted(target.iterdir()) if p.is_file()},
    }
    receipts["pinned_after"] = {name: sha256(PINNED / name) for name in PINNED_FILES}
    assert receipts["pinned_after"] == pinned["file_sha256"], "Pinned release changed"
    assert all(
        b["coverage_passed"] and b["audit_seed_policy"]["passed"] for b in receipts["builds"]
    )
    assert all(b["independent_sql_agrees"] for b in receipts["builds"])
    assert not receipts["pinned"]["coverage"]["passed"]
    save(out / "acceptance.json", receipts)
    print(
        json.dumps(
            {
                "pinned_failed": pinned["coverage"]["failed"],
                "builds": [
                    {
                        k: b[k]
                        for k in (
                            "seed",
                            "coverage_passed",
                            "independent_sql_agrees",
                            "generation_seconds",
                        )
                    }
                    for b in receipts["builds"]
                ],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
