"""Build the tool-ready SQLite datasets and package each one for publication.

    EXPANDER_GATEWAY_RPM=1 .venv/bin/python scripts/build_tool_datasets.py
    .venv/bin/python scripts/build_tool_datasets.py --only hotel-upgrades hotel-control

Every dataset is built from its reviewed recipe by the engine, which runs the realism and
hidden-rule gates, then packaged with its agent tools by ``expander.toolkit.package``. Control
datasets reuse a planted recipe with every planted case removed. Their ground truth records
that the sibling's rules fail on them, so they can test whether an agent invents a rule.

Northwind draws new company names from DeepSeek through the gateway; responses are cached
under runs/model-cache-20261211 so a rebuild repeats them. The rest makes no model calls.
"""

import argparse
import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from expander.engine import build
from expander.examples import create_example
from expander.hidden_rules import audit_hidden_rules
from expander.spec import Recipe
from expander.toolkit.package import DOMAINS, domain_class, package

OUT = ROOT / "runs/datasets-20261211"
CACHE = ROOT / "runs/model-cache-20261211"
FIXTURES = ROOT / "runs/dataset-audit-IMGuNesM"
HOTEL = ROOT / "expander/example_data/hotel-hidden-rules.json"

SOURCES = {
    "hotel": {
        "seed": "example:hotel-hidden-rules",
        "title": "the EnvironmentExpander hotel prototype (6 hotels, 12 guests, 16 bookings)",
        "license": "mit",
        "origin": "The hotel seed is the EnvironmentExpander prototype, written for this project.",
    },
    "chinook": {
        "seed": FIXTURES / "chinook.sqlite",
        "title": "the Chinook sample database of a digital music store",
        "license": "mit",
        "origin": (
            "The seed is the [Chinook database](https://github.com/lerocha/chinook-database/tree/"
            "7f67772503d71ba90f19283c38e93923addb43fa) by Luis Rocha, used under its MIT "
            "license in `LICENSE-chinook`."
        ),
        "license_file": ROOT / "licenses/chinook-database.md",
    },
    "northwind": {
        "seed": FIXTURES / "northwind.sqlite",
        "title": "the extended SQLite edition of the Northwind Traders sample database",
        "license": "mit",
        "origin": (
            "The seed is the [Northwind SQLite edition](https://github.com/jpwhite3/"
            "northwind-SQLite3/tree/4f56e7f5906dfd23b25244c5bfe8fb5da6402efd) by JP White, "
            "used under its MIT license in `LICENSE-northwind`."
        ),
        "license_file": ROOT / "licenses/northwind-SQLite3.txt",
    },
}

# A read call per domain for the dataset card, which the build runs before writing it.
EXAMPLE_CALLS = {
    "hotel": ("search_hotels", {"tier": "signature"}),
    "chinook": ("search_tracks", {"artist": "Miles Davis"}),
    "northwind": ("search_products", {"category": "Seafood"}),
}

# name: (domain, recipe, sibling for a control, one-line description)
DATASETS = {
    "hotel-upgrades": (
        "hotel",
        HOTEL,
        None,
        "Hotel reservations where two unwritten practices decide confirmations and upgrades.",
    ),
    "hotel-loyalty-city": (
        "hotel",
        ROOT / "recipes/hotel-loyalty-city.json",
        None,
        "Hotel reservations with two different unwritten practices about loyalty and one city.",
    ),
    "hotel-subtle": (
        "hotel",
        ROOT / "recipes/hotel-subtle.json",
        None,
        "The hotel-upgrades practices at weak rates, so finding them takes many more bookings.",
    ),
    "hotel-control": (
        "hotel",
        HOTEL,
        "hotel-upgrades",
        "The hotel-upgrades environment with no unwritten practices, as a control.",
    ),
    "chinook-store": (
        "chinook",
        ROOT / "recipes/chinook-store.json",
        None,
        "A digital music store where new customers' support agents follow unwritten routing.",
    ),
    "chinook-subtle": (
        "chinook",
        ROOT / "recipes/chinook-subtle.json",
        None,
        "The chinook-store routing at weaker rates, so finding it takes many more customers.",
    ),
    "chinook-control": (
        "chinook",
        ROOT / "recipes/chinook-store.json",
        "chinook-store",
        "The chinook-store environment with no unwritten routing, as a control.",
    ),
    "northwind-trading": (
        "northwind",
        ROOT / "recipes/northwind-trading.json",
        None,
        "A wholesale order desk where unwritten deals set line discounts.",
    ),
    "northwind-control": (
        "northwind",
        ROOT / "recipes/northwind-trading.json",
        "northwind-trading",
        "The northwind-trading environment with no unwritten deals, as a control.",
    ),
}


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def control(recipe):
    """The recipe with every case of a planted effect field removed and no hidden rules."""
    data = json.loads(recipe.model_dump_json())
    effects = {(rule["table"], rule["effect"]["field"]) for rule in data["hidden_rules"]}
    for entity in data["entities"]:
        for field, generator in entity["generators"].items():
            if (entity["table"], field) in effects:
                generator["cases"] = []
    data["hidden_rules"] = []
    data["name"] += " (control without planted rules)"
    return Recipe.model_validate(data)


def environment(domain, directory):
    seed = SOURCES[domain]["seed"]
    if isinstance(seed, str) and seed.startswith("example:"):
        return create_example(seed.split(":", 1)[1], directory)
    subprocess.run(
        [sys.executable, "-m", "expander.cli", "import", str(seed), str(directory)],
        check=True,
        capture_output=True,
        cwd=ROOT,
    )
    return directory


def counts(database):
    with sqlite3.connect(database) as db:
        tables = [
            r[0]
            for r in db.execute(
                "SELECT name FROM sqlite_schema WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
                " ORDER BY name"
            )
        ]
        return {t: db.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in tables}


def readme(name, domain, description, recipe, seed_counts, final_counts, receipt, sibling):
    source = SOURCES[domain]
    package_name = f"{domain}_env"
    _, cls, _ = DOMAINS[domain]
    rows = "\n".join(
        f"| {table} | {seed_counts[table]:,} | {final_counts[table] - seed_counts[table]:,} |"
        for table in final_counts
        if final_counts[table] != seed_counts[table]
    )
    kept = sorted(t for t in final_counts if final_counts[t] == seed_counts[t])
    if receipt["hidden_rules"]:
        hidden = (
            f"This environment has {len(receipt['hidden_rules'])} planted hidden rules.\n"
            "No agent-facing text states them; an agent can only infer them from the records "
            "and from what the write tools decide.\n"
            "Their statements, planted rates and audits are in "
            "`ground_truth/hidden_rules.json`.\n"
            "The write tools decide new records with the same reviewed choices, and "
            f"{receipt['tool_calls_audited']:,} simulated tool calls planted every rule at "
            "its declared rate."
        )
    elif sibling:
        hidden = (
            f"This is a control for `{sibling}`: the same recipe and seed with every planted "
            "case removed, so there is no hidden rule to find.\n"
            f"`ground_truth/control_audit.json` shows that `{sibling}`'s rules fail here."
        )
    else:
        hidden = "No hidden rules are planted."
    tools = ", ".join(f"`{t}`" for t in receipt["tool_names"])
    return f"""---
license: {source["license"]}
language:
- en
tags:
- synthetic
- sqlite
- agent-environment
- tool-use
- hidden-information
pretty_name: {name}
---
# {name}

{description}

The data expands {source["title"]} with the EnvironmentExpander engine from a reviewed recipe.
Seed records are unchanged; every new record passed the build's integrity, realism and hidden-rule checks.
{source["origin"]}

## Contents

| Table | Seed rows | New rows |
| --- | --- | --- |
{rows}

Tables kept as in the seed: {", ".join(kept)}.

- `environment/` is everything an agent may see: `database.sqlite`, `policy.md`, `tools.json` and the `{package_name}` Python package that runs the tools.
- `ground_truth/` is for the harness and graders only.
  Keep it out of the agent's context and sandbox.
- `build/` holds the recipe, the build report and the packaging verification.

## Run the tools

The tool package uses only the Python standard library.

```python
import sys

sys.path.insert(0, "environment")
from {package_name} import {cls}

with {cls}("environment/database.sqlite", outcomes="ground_truth/outcomes.json") as env:
    schemas = env.tool_schemas()  # OpenAI-style function schemas, also in tools.json
    result = env.call("{EXAMPLE_CALLS[domain][0]}", {json.dumps(EXAMPLE_CALLS[domain][1])})
    env.reset(seed=1)  # fresh copy of the database for a new episode
```

`call` returns `{{"ok": true, "result": ...}}` or `{{"ok": false, "error": {{"code", "message"}}}}`.
A failed call changes nothing.
Every episode works on an in-memory copy, so `database.sqlite` never changes.
`env.digest()` hashes the current state for comparing end states.

Tools: {tools}.
Write tools: {", ".join(f"`{t}`" for t in receipt["write_tools"])}.

## Hidden information

{hidden}

## Limitations

- New people's names come from a reviewed US name vocabulary, including for customers abroad.
- Realism checks are lexical and statistical; no human has reviewed these records.
- Task generation, solvability and difficulty have not been evaluated on this release.
"""


def build_one(name):
    domain, recipe_path, sibling, _ = DATASETS[name]
    target = OUT / name
    if target.exists():
        raise SystemExit(f"{target} exists; remove it or choose another name")
    recipe = Recipe.model_validate_json(Path(recipe_path).read_text())
    if sibling:
        recipe = control(recipe)
    source = environment(domain, target / "source")
    (source / "recipe.json").write_text(recipe.model_dump_json(indent=2) + "\n")
    seed_counts = counts(source / "seed.sqlite")
    # Only text generators on tables that gain rows call the model.
    allow_model = any(
        g.kind in {"text", "model"}
        for e in recipe.entities
        if (e.target_count or 0) > seed_counts[e.table]
        for g in e.generators.values()
    )
    result = build(
        source,
        recipe,
        target / "builds",
        allow_model=allow_model,
        cache_dir=CACHE if allow_model else None,
    )
    build_dir = target / "builds" / result["id"]
    receipt = package(domain, build_dir, source / "seed.sqlite", recipe, target / "package")
    from expander.toolkit.package import domain_class

    receipt["tool_names"] = sorted(domain_class(domain).tool_methods())
    pkg = target / "package"
    if sibling:
        sibling_recipe = Recipe.model_validate_json(Path(DATASETS[sibling][1]).read_text())
        with (
            sqlite3.connect(pkg / "environment/database.sqlite") as db,
            sqlite3.connect(source / "seed.sqlite") as seed,
        ):
            audit = audit_hidden_rules(db, seed, sibling_recipe.hidden_rules)
        if audit["passed"] or any(r["planted"]["when"]["passed"] for r in audit["rules"]):
            raise SystemExit(f"{name}: the control still shows {sibling}'s rules")
        (pkg / "ground_truth/control_audit.json").write_text(
            json.dumps({"control_for": sibling, "audit": audit}, indent=2, default=str) + "\n"
        )
    final_counts = counts(pkg / "environment/database.sqlite")
    receipt |= {
        "name": name,
        "source_sha256": None
        if isinstance(SOURCES[domain]["seed"], str)
        else sha256(SOURCES[domain]["seed"]),
        "recipe_sha256": sha256(source / "recipe.json"),
        "build_id": result["id"],
        "realism_passed": result["report"]["realism"]["passed"],
        "model_calls": allow_model,
        "counts": {t: [seed_counts[t], final_counts[t]] for t in final_counts},
    }
    (pkg / "build/verification.json").write_text(json.dumps(receipt, indent=2) + "\n")
    card(name)
    print(json.dumps({k: receipt[k] for k in ("name", "tools", "hidden_rules")}), flush=True)


def card(name):
    """Write a packaged dataset's card from its own receipt, after running its example call."""
    domain, _, sibling, description = DATASETS[name]
    pkg = OUT / name / "package"
    receipt = json.loads((pkg / "build/verification.json").read_text())
    recipe = Recipe.model_validate_json((pkg / "build/recipe.json").read_text())
    tool, arguments = EXAMPLE_CALLS[domain]
    environment = domain_class(domain)
    with environment(pkg / "environment/database.sqlite") as env:
        example = env.call(tool, arguments)
    if not (example["ok"] and example["result"]):
        raise SystemExit(f"{name}: the card's example call {tool} finds nothing")
    seed_counts = {t: c[0] for t, c in receipt["counts"].items()}
    final_counts = {t: c[1] for t, c in receipt["counts"].items()}
    (pkg / "README.md").write_text(
        readme(name, domain, description, recipe, seed_counts, final_counts, receipt, sibling)
    )
    if "license_file" in SOURCES[domain]:
        shutil.copyfile(SOURCES[domain]["license_file"], pkg / f"LICENSE-{domain}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", nargs="+", choices=sorted(DATASETS))
    parser.add_argument("--cards", action="store_true", help="Only rewrite the dataset cards")
    args = parser.parse_args()
    if args.cards:
        for name in args.only or DATASETS:
            card(name)
        return
    OUT.mkdir(parents=True, exist_ok=True)
    for name in args.only or DATASETS:
        build_one(name)
    # The summary is rebuilt from every packaged dataset's own receipt, so an aborted run
    # never leaves it stale.
    summary = {
        name: json.loads((OUT / name / "package/build/verification.json").read_text())
        for name in DATASETS
        if (OUT / name / "package/build/verification.json").exists()
    }
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    main()
