"""Package a built SQLite environment with its agent tools for publication.

A package has three parts:

- ``environment/`` is what an agent may see: the database, the policy, the tool schemas and
  a standalone Python module that runs the tools.
- ``ground_truth/`` is for the harness only: the outcome choices the write tools draw from
  and the hidden-rule audit.
- ``build/`` records how the data was made: the recipe and the build report.

Packaging fails unless the packaged module imports and runs in a clean interpreter, every
read tool answers, and records created through the write tools plant every hidden rule at
its declared rate, measured with the same audit as the generated data.
"""

import importlib
import json
import random
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

from ..hidden_rules import audit_hidden_rules
from ..spec import Recipe

HERE = Path(__file__).parent

# Domain name: (module, environment class, {table: fields the business decides}).
DOMAINS = {
    "hotel": ("hotel", "HotelEnvironment", {"bookings": ("status", "room_upgraded")}),
    "chinook": ("chinook", "ChinookEnvironment", {"Customer": ("SupportRepId",)}),
    "northwind": (
        "northwind",
        "NorthwindEnvironment",
        {"Orders": ("ShipVia",), "Order Details": ("Discount",)},
    ),
}


def ids(env, sql):
    return [row[0] for row in env.db.execute(sql)]


def simulate_hotel(env, calls=4000):
    """Booking requests for random guests at random hotels."""
    rng = random.Random(1)
    guests, hotels = ids(env, "SELECT id FROM guests"), ids(env, "SELECT id FROM hotels")
    for _ in range(calls):
        arguments = {
            "guest_id": rng.choice(guests),
            "hotel_id": rng.choice(hotels),
            "nights": rng.randint(1, 7),
        }
        result = env.call("request_booking", arguments)
        if not result["ok"]:
            raise RuntimeError(f"request_booking failed: {result}")
    return calls


def simulate_chinook(env, calls=1500):
    """New accounts whose countries follow the existing customers' countries."""
    rng = random.Random(2)
    countries = ids(env, "SELECT Country FROM Customer")
    for index in range(calls):
        result = env.call(
            "register_customer",
            {
                "first_name": "Probe",
                "last_name": f"Customer{index}",
                "email": f"probe{index}@example.invalid",
                "country": rng.choice(countries),
            },
        )
        if not result["ok"]:
            raise RuntimeError(f"register_customer failed: {result}")
    return calls


def simulate_northwind(env, calls=800):
    """Small orders for random customers; orders the stock cannot fill are skipped."""
    rng = random.Random(3)
    customers = ids(env, "SELECT CustomerID FROM Customers")
    products = ids(env, "SELECT ProductID FROM Products WHERE Discontinued = '0'")
    placed = 0
    for _ in range(calls):
        chosen = rng.sample(products, rng.randint(1, 3))
        items = [{"product_id": p, "quantity": 1} for p in chosen]
        result = env.call("place_order", {"customer_id": rng.choice(customers), "items": items})
        if result["ok"]:
            placed += 1
        elif result["error"]["code"] != "insufficient_stock":
            raise RuntimeError(f"place_order failed: {result}")
    return placed


SIMULATIONS = {
    "hotel": simulate_hotel,
    "chinook": simulate_chinook,
    "northwind": simulate_northwind,
}


def domain_class(domain):
    module, name, _ = DOMAINS[domain]
    return getattr(importlib.import_module(f"expander.toolkit.{module}"), name)


def outcomes_from_recipe(recipe, decided):
    """The conditional choices behind each decided field, with the lookups they read."""
    tables = {}
    for table, fields in decided.items():
        entity = next(e for e in recipe.entities if e.table == table)
        context, choices = {}, {}
        for field in fields:
            gen = entity.generators[field]
            if gen.kind not in {"conditional", "choice"}:
                raise ValueError(f"{table}.{field} is a {gen.kind} generator, not a choice")
            weights = list(gen.weights) or [1.0] * len(gen.values)
            choices[field] = {
                "values": list(gen.values),
                "weights": weights,
                "cases": [
                    {"when": dict(case.when), "weights": list(case.weights)} for case in gen.cases
                ],
            }
            for name in gen.inputs:
                if name in fields or name in entity.generators:
                    continue
                lookup = entity.context.get(name)
                if lookup is None or lookup.kind != "lookup":
                    raise ValueError(f"{table}.{field} reads {name}, which is not a lookup")
                context[name] = {"via": list(lookup.via), "field": lookup.target_field}
        tables[table] = {"context": context, "fields": choices}
    return {"version": 1, "tables": tables}


def module_files(domain):
    module, _, _ = DOMAINS[domain]
    return {
        "runtime.py": (HERE / "runtime.py").read_text(),
        "tools.py": (HERE / f"{module}.py").read_text(),
    }


def write_module(domain, directory):
    """The standalone package: runtime, domain tools and an __init__ that exports both."""
    _, name, _ = DOMAINS[domain]
    directory.mkdir(parents=True)
    for file, text in module_files(domain).items():
        (directory / file).write_text(text)
    (directory / "__init__.py").write_text(
        f'"""Agent tools for the {domain} environment."""\n\n'
        "from .runtime import Environment, ToolError, tool\n"
        f"from .tools import POLICY, {name}\n\n"
        f'__all__ = ["Environment", "POLICY", "ToolError", "{name}", "tool"]\n'
    )


SMOKE = """
import json, sys
sys.path.insert(0, sys.argv[1])
import {package} as env
cls = env.{name}
with cls(sys.argv[2], outcomes=sys.argv[3]) as e:
    schemas = cls.tool_schemas()
    assert json.loads(open(sys.argv[4]).read()) == schemas
    unknown = e.call("no_such_tool", {{}})
    bad = e.call(schemas[0]["function"]["name"], {{"not_an_argument": 1}})
    print(json.dumps({{"tools": len(schemas), "unknown": unknown["ok"], "bad": bad["ok"]}}))
"""


def smoke_test(package_root, package, name, database, outcomes, tools_json):
    """Import the packaged module in an isolated interpreter and check its schemas."""
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            SMOKE.format(package=package, name=name),
            str(package_root),
            str(database),
            str(outcomes),
            str(tools_json),
        ],
        capture_output=True,
        text=True,
        check=False,
        cwd=tempfile.gettempdir(),
    )
    if result.returncode != 0:
        raise RuntimeError(f"Packaged module failed in a clean interpreter:\n{result.stderr}")
    report = json.loads(result.stdout)
    if report["unknown"] or report["bad"]:
        raise RuntimeError("Packaged module accepted an unknown tool or argument")
    return report


def tool_planting(domain, database, outcomes_file, rules, simulate):
    """Create records through the write tools, then audit them like generated data."""
    cls = domain_class(domain)
    with tempfile.TemporaryDirectory() as work:
        before, after = Path(work) / "before.sqlite", Path(work) / "after.sqlite"
        shutil.copyfile(database, before)
        with cls(database, outcomes=outcomes_file, seed=7) as env:
            calls = simulate(env)
            env.save(after)
        with sqlite3.connect(after) as db, sqlite3.connect(before) as seed_db:
            audit = audit_hidden_rules(db, seed_db, rules)
    return {"calls": calls, "audit": audit}


def package(domain, build_dir, seed_database, recipe, output, simulate=None):
    """Write the package for one built environment and return its verification receipt."""
    _, name, decided = DOMAINS[domain]
    cls = domain_class(domain)
    build_dir, output = Path(build_dir), Path(output)
    if output.exists():
        raise ValueError(f"{output} already exists; choose a new directory")
    module = importlib.import_module(cls.__module__)
    environment, truth, record = output / "environment", output / "ground_truth", output / "build"
    for directory in (environment, truth, record):
        directory.mkdir(parents=True)

    database = environment / "database.sqlite"
    shutil.copyfile(build_dir / "clean.sqlite", database)
    (environment / "policy.md").write_text(module.POLICY)
    schemas = cls.tool_schemas()
    (environment / "tools.json").write_text(json.dumps(schemas, indent=2) + "\n")
    package_name = f"{domain.replace('-', '_')}_env"
    write_module(domain, environment / package_name)

    outcomes = outcomes_from_recipe(recipe, decided)
    outcomes_file = truth / "outcomes.json"
    outcomes_file.write_text(json.dumps(outcomes, indent=2) + "\n")

    # The hidden check reads the docs and tool text exactly as the agent will see them.
    rules = list(recipe.hidden_rules)
    with tempfile.TemporaryDirectory() as work:
        agent_view = Path(work)
        (agent_view / "docs.md").write_text(module.POLICY)
        (agent_view / "tools.json").write_text(json.dumps(schemas))
        with sqlite3.connect(database) as db, sqlite3.connect(seed_database) as seed:
            data_audit = audit_hidden_rules(db, seed, rules, agent_view)
    if not data_audit["passed"]:
        raise ValueError(f"Hidden rules fail on the packaged agent view: {data_audit['failed']}")

    simulate = simulate or SIMULATIONS[domain]
    planting = tool_planting(domain, database, outcomes_file, rules, simulate) if rules else None
    if planting and not planting["audit"]["passed"]:
        raise ValueError(f"Write tools do not plant the hidden rules: {planting['audit']}")

    smoke = smoke_test(
        environment, package_name, name, database, outcomes_file, environment / "tools.json"
    )
    (truth / "hidden_rules.json").write_text(
        json.dumps(
            {
                "rules": [json.loads(rule.model_dump_json()) for rule in rules],
                "data_audit": data_audit,
                "tool_audit": planting,
            },
            indent=2,
            default=str,
        )
        + "\n"
    )
    shutil.copyfile(build_dir / "recipe.json", record / "recipe.json")
    shutil.copyfile(build_dir / "report.json", record / "report.json")
    receipt = {
        "domain": domain,
        "tools": smoke["tools"],
        "write_tools": sorted(n for n, m in cls.tool_methods().items() if m.__tool__["write"]),
        "hidden_rules": [rule.id for rule in rules],
        "data_audit_passed": data_audit["passed"],
        "tool_audit_passed": planting["audit"]["passed"] if planting else None,
        "tool_calls_audited": planting["calls"] if planting else 0,
    }
    (record / "verification.json").write_text(json.dumps(receipt, indent=2) + "\n")
    return receipt


def load_recipe(build_dir):
    return Recipe.model_validate_json((Path(build_dir) / "recipe.json").read_text())
