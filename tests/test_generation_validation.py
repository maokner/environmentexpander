"""Catch fixture adaptation errors before spending any gateway calls."""

import json

import pytest

from expander.database import connect
from expander.spec import Recipe
from scripts.validate_generation import prepare


@pytest.mark.parametrize("domain", ["retail", "airline"])
def test_live_validation_fixture_preserves_source_rows_and_builds_a_valid_recipe(tmp_path, domain):
    user = {
        "name": {"first_name": "Ada", "last_name": "Lake"},
        "email": "ada@example.com",
        "address": {"city": "Boston", "state": "MA", "zip": "02101"},
    }
    original = {"users": {"seed-user": user}}
    if domain == "retail":
        original["orders"] = {
            "seed-order": {
                "user_id": "seed-user",
                "status": "pending",
                "items": [{"price": 12}, {"price": 20}],
            }
        }
    else:
        # A source round trip can start and finish at the same airport.
        original["reservations"] = {
            "seed-trip": {
                "user_id": "seed-user",
                "origin": "JFK",
                "destination": "JFK",
                "cabin": "economy",
                "passengers": [{}, {}],
                "flights": [{"price": 100}, {"price": 120}],
            }
        }
    upstream = tmp_path / "upstream/data/tau2/domains" / domain
    upstream.mkdir(parents=True)
    (upstream / "db.json").write_text(json.dumps(original))
    recipe = prepare(tmp_path / "upstream", tmp_path / "source", domain, 32)
    Recipe.model_validate(recipe.model_dump())
    with connect(tmp_path / "source/seed.sqlite", True) as db:
        table = "purchases" if domain == "retail" else "itineraries"
        assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM customers").fetchone()[0] == 1
