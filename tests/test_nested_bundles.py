import json
import sqlite3
import tomllib
from pathlib import Path

import pytest
from pydantic import ValidationError

from expander.database import backup
from expander.engine import audit_expansion, build
from expander.rules import validate_references
from expander.spec import Generator, Recipe
from expander.telecom_native import Unrepresentable, native_to_sqlite, normalize, sqlite_to_native

ROOT = Path(__file__).resolve().parents[1]
SEED = ROOT / "runs/tau2-upstream/data/tau2/domains/telecom/db.toml"
RECIPE = ROOT / "recipes/telecom-native.json"
pytestmark = pytest.mark.skipif(not SEED.exists(), reason="pinned tau2 telecom seed not present")


def native():
    return tomllib.loads(SEED.read_text())


def small_recipe(**updates):
    """The reviewed recipe at a tenth of its size."""
    recipe = json.loads(RECIPE.read_text())
    sizes = {"customer": 25, "line": 75, "device": 75, "bill": 50, "payment_method": 33}
    for entity in recipe["entities"]:
        if entity["table"] in sizes:
            entity["target_count"] = {
                "customer": 4,
                "line": 9,
                "device": 9,
                "bill": 6,
                "payment_method": 4,
            }[entity["table"]] + sizes[entity["table"]]
    recipe.update(updates)
    return Recipe.model_validate(recipe)


@pytest.fixture
def environment(tmp_path):
    seed = tmp_path / "telecom.sqlite"
    native_to_sqlite(native(), seed)
    (tmp_path / "env").mkdir()
    backup(seed, tmp_path / "env/seed.sqlite")
    return tmp_path / "env"


def test_native_seed_round_trips_exactly(tmp_path):
    path = native_to_sqlite(native(), tmp_path / "t.sqlite")
    assert sqlite_to_native(path) == normalize(native())
    state = native()
    state["customers"][1]["line_ids"].append(state["customers"][0]["line_ids"][0])
    with pytest.raises(Unrepresentable, match="listed by two customers"):
        native_to_sqlite(state, tmp_path / "bad.sqlite")
    assert not (tmp_path / "bad.sqlite").exists()


def test_nested_bundle_build_is_native_consistent(environment, tmp_path):
    result = build(environment, small_recipe(), tmp_path / "out", allow_model=False)
    report = result["report"]
    clean = tmp_path / "out" / result["id"] / "clean.sqlite"
    assert report["coverage"]["passed"], report["coverage"]["failed"]
    db = sqlite3.connect(clean)
    pairs = db.execute(
        """SELECT count(*) FROM bill b JOIN line l ON l.customer_id = b.customer_id
           WHERE b.bill_id LIKE 'B-G%'"""
    ).fetchone()[0]
    assert report["resolved_target_counts"]["bill_line_item"] == 12 + pairs
    # One plan charge per customer line on every new bill, priced from the line's plan.
    assert not db.execute(
        """SELECT b.bill_id FROM bill b JOIN line l ON l.customer_id = b.customer_id
           WHERE b.bill_id LIKE 'B-G%' GROUP BY b.bill_id, l.line_id
           HAVING (SELECT count(*) FROM bill_line_item i JOIN plan p ON p.plan_id = l.plan_id
                   WHERE i.bill_id = b.bill_id AND i.line_id = l.line_id
                   AND i.amount = p.price_per_month
                   AND i.description = p.name || ' - Line ' || l.phone_number) != 1"""
    ).fetchall()
    assert not db.execute(
        """SELECT b.bill_id FROM bill b JOIN bill_line_item i ON i.bill_id = b.bill_id
           GROUP BY b.bill_id HAVING abs(b.total_due - sum(i.amount)) > 1e-9"""
    ).fetchall()
    devices = [r[0] for r in db.execute("SELECT device_id FROM line WHERE line_id LIKE 'L-G%'")]
    assert len(devices) == len(set(devices)) == 75
    db.close()
    state = sqlite_to_native(clean)
    assert state["customers"][:4] == normalize(native())["customers"]
    again = native_to_sqlite(state, tmp_path / "again.sqlite")
    assert sqlite_to_native(again) == state
    audit = audit_expansion(environment, small_recipe(), clean)
    assert audit["hard_pass"]


def test_audit_detects_cross_bundle_reference_and_stale_lookup(environment, tmp_path):
    recipe = small_recipe()
    result = build(environment, recipe, tmp_path / "out", allow_model=False)
    clean = tmp_path / "out" / result["id"] / "clean.sqlite"
    db = sqlite3.connect(clean)
    bill, customer = db.execute(
        "SELECT bill_id, customer_id FROM bill WHERE bill_id LIKE 'B-G%' LIMIT 1"
    ).fetchone()
    other = db.execute(
        "SELECT line_id FROM line WHERE line_id LIKE 'L-G%' AND customer_id != ? LIMIT 1",
        (customer,),
    ).fetchone()[0]
    with db:
        db.execute(
            "UPDATE bill_line_item SET line_id = ? WHERE bill_id = ? AND position = 0",
            (other, bill),
        )
    db.close()
    audit = audit_expansion(environment, recipe, clean)
    failed = {
        c["id"]
        for c in audit["joined"]["owned_children"]
        + audit["joined"]["eligible_references"]
        + audit["joined"]["derived_fields"]
        if not c["passed"]
    }
    assert {"plan-charge-line", "bill-plan-charges", "derived-bill_line_item"} <= failed


def test_coverage_gate_refuses_a_biased_build(environment, tmp_path):
    recipe = small_recipe()
    behavior = next(b for b in recipe.coverage if b.id == "item-types")
    behavior.shares[0].category = "Fee"
    with pytest.raises(ValueError, match="Reviewed coverage failed: item-types"):
        build(environment, recipe, tmp_path / "out", allow_model=False)
    assert not any((tmp_path / "out").iterdir())


def test_recipe_validation_rejects_unsound_extensions(environment):
    from expander.database import inspect

    schema = inspect(environment / "seed.sqlite")
    with pytest.raises(ValidationError, match="exactly its inputs"):
        Generator(kind="derived", operation="format", template="{a} {b}", inputs=["a"])
    with pytest.raises(ValidationError, match="placeholders"):
        Generator(kind="derived", operation="format", template="{a.__class__}", inputs=["a"])
    data = json.loads(small_recipe().model_dump_json())
    item = next(e for e in data["entities"] if e["table"] == "bill_line_item")
    item["target_count"] = 40
    with pytest.raises(ValueError, match="target_count empty exactly"):
        validate_references(Recipe.model_validate(data), schema)
    data = json.loads(small_recipe().model_dump_json())
    lines = next(r for r in data["owned_children"] if r["id"] == "customer-lines")
    data["owned_children"].remove(lines)
    data["owned_children"].append(lines)  # lines would now be generated after bills
    with pytest.raises(ValueError, match="generated earlier"):
        validate_references(Recipe.model_validate(data), schema)
    data = json.loads(small_recipe().model_dump_json())
    item = next(e for e in data["entities"] if e["table"] == "bill_line_item")
    item["generators"]["amount"]["via"] = ["bill_id", "plan_id"]
    with pytest.raises(ValueError, match="not one declared foreign key"):
        validate_references(Recipe.model_validate(data), schema)
