"""Validate the reusable generator on explicit relational projections of tau2 data.

The projections exercise generic SQL generation, not the complete upstream tools.
Optional upstream pilots separately validate complete original-schema environment records.
"""

import argparse
import json
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from expander.customer_identity import DOMAINS, EMAIL, placeholder_domain
from expander.database import connect, inspect
from expander.engine import build, dump
from expander.recipe import starter
from expander.spec import DiversityTarget, GenerationGroup, Generator


def prepare(checkout, root, domain, records):
    original = json.loads((checkout / "data/tau2/domains" / domain / "db.json").read_text())
    root.mkdir(parents=True, exist_ok=False)
    with sqlite3.connect(root / "seed.sqlite") as db:
        db.execute("""CREATE TABLE customers(id TEXT PRIMARY KEY, first_name TEXT NOT NULL,
                      last_name TEXT NOT NULL, email TEXT NOT NULL, city TEXT NOT NULL,
                      state TEXT NOT NULL, zip TEXT NOT NULL)""")
        db.executemany(
            "INSERT INTO customers VALUES(?,?,?,?,?,?,?)",
            [
                (
                    uid,
                    u["name"]["first_name"],
                    u["name"]["last_name"],
                    u["email"],
                    u["address"]["city"],
                    u["address"]["state"],
                    u["address"]["zip"],
                )
                for uid, u in original["users"].items()
            ],
        )
        if domain == "retail":
            db.execute("""CREATE TABLE purchases(id TEXT PRIMARY KEY,
                        customer_id TEXT NOT NULL REFERENCES customers(id),
                        status TEXT NOT NULL CHECK(status IN ('pending','processed','delivered','cancelled')),
                        quantity INTEGER NOT NULL CHECK(quantity BETWEEN 1 AND 60),
                        unit_price REAL NOT NULL CHECK(unit_price>0),
                        total REAL NOT NULL CHECK(total>0))""")
            values = []
            for oid, order in original["orders"].items():
                qty = len(order["items"])
                total = sum(item["price"] for item in order["items"])
                values.append((oid, order["user_id"], order["status"], qty, total / qty, total))
            db.executemany("INSERT INTO purchases VALUES(?,?,?,?,?,?)", values)
        else:
            db.execute("""CREATE TABLE itineraries(id TEXT PRIMARY KEY,
                        customer_id TEXT NOT NULL REFERENCES customers(id),
                        origin TEXT NOT NULL, destination TEXT NOT NULL,
                        cabin TEXT NOT NULL CHECK(cabin IN ('basic_economy','economy','business')),
                        passenger_count INTEGER NOT NULL CHECK(passenger_count BETWEEN 1 AND 6),
                        fare_per_person REAL NOT NULL CHECK(fare_per_person>0),
                        base_fare REAL NOT NULL CHECK(base_fare>0))""")
            db.executemany(
                "INSERT INTO itineraries VALUES(?,?,?,?,?,?,?,?)",
                [
                    (
                        rid,
                        r["user_id"],
                        r["origin"],
                        r["destination"],
                        r["cabin"],
                        len(r["passengers"]),
                        sum(f["price"] for f in r["flights"]),
                        sum(f["price"] for f in r["flights"]) * len(r["passengers"]),
                    )
                    for rid, r in original["reservations"].items()
                ],
            )
    recipe = starter(inspect(root / "seed.sqlite"))
    recipe.backend = "gateway"
    recipe.name = f"tau2 {domain} relational validation"
    recipe.seed = 20261116 if domain == "retail" else 20261117
    recipe.batch_size = 8
    recipe.max_attempts = 6
    customers = next(e for e in recipe.entities if e.table == "customers")
    customers.target_count += records
    for field in ("first_name", "last_name", "email"):
        customers.generators[field] = Generator(
            kind="model",
            unique=field == "email",
            value_format="email" if field == "email" else "none",
        )
    customers.generation_groups = [
        GenerationGroup(mode="sample", sampling="coverage", fields=["city", "state", "zip"]),
        GenerationGroup(
            fields=["first_name", "last_name", "email"],
            guidance="Create varied fictional full names and name-derived emails. "
            "No example.com/org/net or other placeholder domains. Use multiple name-derived "
            f"formats and varied providers from {list(DOMAINS)}. Do not reuse seed identities.",
            axes={
                "email_style": [
                    "first.last",
                    "first_last",
                    "flast",
                    "first-last",
                    "last.first",
                    "firstlast",
                ],
                "identity": [
                    "invent a fresh full name",
                    "avoid common repeated model names",
                    "choose a different surname from recent customers",
                    "vary first-name length",
                ],
            },
        ),
    ]
    customers.diversity = [
        DiversityTarget(fields=["first_name", "last_name"], unique=True, min_novel_fraction=1),
        DiversityTarget(fields=["email"], unique=True, min_novel_fraction=1),
        DiversityTarget(fields=["first_name"], min_distinct=max(6, records // 2), max_share=0.15),
        DiversityTarget(fields=["last_name"], min_distinct=max(6, records // 2), max_share=0.15),
        DiversityTarget(fields=["city"], min_distinct=6, max_share=0.25),
    ]
    activity = next(e for e in recipe.entities if e.table != "customers")
    activity.target_count += records * 2
    activity.generators["customer_id"].reference_scope = "generated"
    activity.diversity = [
        DiversityTarget(fields=["customer_id"], min_distinct=records, max_share=0.1)
    ]
    if domain == "retail":
        activity.generators["status"] = Generator(
            kind="choice",
            values=["pending", "processed", "delivered", "cancelled"],
            sampling="coverage",
        )
        for field in ("quantity", "unit_price"):
            activity.generators[field] = Generator(kind="model")
        activity.generators["total"] = Generator(
            kind="derived", operation="product", inputs=["quantity", "unit_price"]
        )
        activity.generation_groups = [
            GenerationGroup(
                fields=["quantity", "unit_price"],
                guidance="Produce credible synthetic purchases with varied counts of items and per-item prices, "
                "including unusual but plausible workloads. quantity must be an integer from 1 to 60. "
                "unit_price must be positive with exactly two decimal places.",
                axes={
                    "workload": [
                        "small basket of 1-3 items",
                        "medium basket of 4-9 items",
                        "large basket of 10-25 items",
                        "bulk purchase of 26-60 items",
                    ],
                    "budget": [
                        "low-priced everyday goods",
                        "mid-priced goods",
                        "premium-priced goods",
                    ],
                },
            )
        ]
        activity.diversity += [
            DiversityTarget(fields=["quantity"], min_distinct=8, max_share=0.2),
            DiversityTarget(
                fields=["quantity", "unit_price"], min_distinct=records, min_novel_fraction=0.8
            ),
        ]
    else:
        activity.generators["cabin"] = Generator(
            kind="choice", values=["basic_economy", "economy", "business"], sampling="coverage"
        )
        activity.generators["fare_per_person"] = Generator(kind="model")
        activity.generators["passenger_count"] = Generator(kind="model")
        activity.generators["base_fare"] = Generator(
            kind="derived", operation="product", inputs=["passenger_count", "fare_per_person"]
        )
        activity.generation_groups = [
            GenerationGroup(mode="sample", sampling="coverage", fields=["origin", "destination"]),
            GenerationGroup(
                fields=["passenger_count", "fare_per_person"],
                guidance="Create plausible varied passenger parties and fares consistent with cabin and route. "
                "Passenger count must be an integer from 1 to 6. Fare must be positive with two decimal places.",
                axes={
                    "party": ["solo traveler", "couple", "family of 3-4", "group of 5-6"],
                    "fare": ["discounted fare", "typical fare", "expensive flexible fare"],
                },
            ),
        ]
        activity.diversity += [
            DiversityTarget(fields=["passenger_count"], min_distinct=5, max_share=0.3),
            DiversityTarget(
                fields=["passenger_count", "fare_per_person"],
                min_distinct=records,
                min_novel_fraction=0.8,
            ),
        ]
    dump(root / "recipe.json", recipe.model_dump())
    (root / "docs.md").write_text(
        "Explicit relational projection of tau2 "
        + domain
        + " records for generic generator validation.\nNot a complete upstream environment.\n"
    )
    dump(root / "tools.json", {})
    return recipe


def run_case(checkout, root, domain, records):
    source = root / domain / "source"
    recipe = prepare(checkout, source, domain, records)
    print(f"{domain}: generating {records} customers and {records * 2} activity rows", flush=True)
    result = build(
        source,
        recipe,
        root / domain / "builds",
        cache_dir=root / "cache",
        progress=lambda state: print(domain + ": " + json.dumps(state), flush=True),
    )
    output = root / domain / "builds" / result["id"]
    counts = {t["table"]: t["before"] for t in result["report"]["tables"]}
    with (
        connect(output / "clean.sqlite", True) as db,
        connect(source / "seed.sqlite", True) as seed,
    ):
        old_ids = {r[0] for r in seed.execute("SELECT id FROM customers")}
        new_users = [
            dict(r) for r in db.execute("SELECT * FROM customers") if r["id"] not in old_ids
        ]
        assert len(new_users) == records
        assert all(
            EMAIL.fullmatch(u["email"]) and not placeholder_domain(u["email"].split("@")[-1])
            for u in new_users
        )
        valid_places = {tuple(r) for r in seed.execute("SELECT city,state,zip FROM customers")}
        assert all((u["city"], u["state"], u["zip"]) in valid_places for u in new_users)
        table = "purchases" if domain == "retail" else "itineraries"
        old_activity = {r[0] for r in seed.execute(f"SELECT id FROM {table}")}
        new_activity = [
            dict(r) for r in db.execute(f"SELECT * FROM {table}") if r["id"] not in old_activity
        ]
        assert len(new_activity) == records * 2
        assert {r["customer_id"] for r in new_activity} == {u["id"] for u in new_users}
        for row in new_activity:
            if domain == "retail":
                assert row["total"] == round(row["quantity"] * row["unit_price"], 2)
            else:
                assert row["base_fare"] == round(row["passenger_count"] * row["fare_per_person"], 2)
        assert not list(db.execute("PRAGMA foreign_key_check"))
    summary = {
        "domain": domain,
        "scope": "relational projection; not complete upstream environment",
        "generated_customers": len(new_users),
        "generated_activity": len(new_activity),
        "source_counts": counts,
        "output": str(output),
        "passed": True,
        "report": result["report"],
    }
    dump(root / domain / "validation.json", summary)
    print(f"{domain}: projection validation passed", flush=True)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, default=Path("runs/tau2-upstream"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--base-url", default="https://gateway.huanzhimao.com:8443/v1")
    parser.add_argument("--records", type=int, default=32)
    parser.add_argument("--upstream-pilots", action="store_true")
    args = parser.parse_args()
    if args.records < 12:
        parser.error("Use at least 12 generated customers to exercise coverage targets")
    os.environ["EXPANDER_GATEWAY_API_KEY"] = args.key_file.read_text().strip()
    os.environ["EXPANDER_GATEWAY_BASE_URL"] = args.base_url
    os.environ["EXPANDER_GATEWAY_MODEL"] = "deepseek-flash"
    os.environ["EXPANDER_GATEWAY_MAX_TOKENS"] = "16384"
    os.environ["EXPANDER_GATEWAY_THINKING"] = "disabled"
    os.environ["EXPANDER_GATEWAY_STREAM"] = "1"
    args.output.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda domain: run_case(args.checkout, args.output, domain, args.records),
                ("retail", "airline"),
            )
        )
    dump(
        args.output / "validation.json",
        {"passed": all(r["passed"] for r in results), "cases": results},
    )
    if args.upstream_pilots:
        from expander.tau_expansion import run

        for domain in ("retail", "airline"):
            report = run(
                args.checkout,
                args.output / f"upstream-{domain}",
                domain,
                batches=2,
                users_per_batch=2,
                staged_baskets=domain == "retail",
            )
            print(
                f"{domain}: complete upstream-schema pilot passed: {report['counts_added']}",
                flush=True,
            )


if __name__ == "__main__":
    main()
