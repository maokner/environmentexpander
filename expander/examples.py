"""Small, reproducible prototype snapshots and recipes shipped with the package."""

import json
import sqlite3
from importlib.resources import files
from pathlib import Path

from .spec import Recipe

NAMES = ("warehouse", "car-rental", "capacity", "grok-text", "hotel-hidden-rules")
SEEDS = {"grok-text": "car-rental", "hotel-hidden-rules": "hotel"}


def create_example(name, destination):
    if name not in NAMES:
        raise ValueError(f"Unknown example: {name}")
    destination = Path(destination)
    if destination.exists():
        raise ValueError("Example destination already exists; choose a new directory")
    assets = files("expander").joinpath("example_data")
    seed_name = SEEDS.get(name, name)
    recipe = Recipe.model_validate_json(assets.joinpath(f"{name}.json").read_text())
    destination.mkdir(parents=True)
    with sqlite3.connect(destination / "seed.sqlite") as db:
        db.executescript(assets.joinpath(f"{seed_name}.sql").read_text())
    (destination / "recipe.json").write_text(recipe.model_dump_json(indent=2) + "\n")
    (destination / "docs.md").write_text(assets.joinpath(f"{seed_name}.md").read_text())
    tools = assets.joinpath(f"{seed_name}.tools.json")
    (destination / "tools.json").write_text(
        tools.read_text() if tools.is_file() else json.dumps({"tools": []}) + "\n"
    )
    return destination
