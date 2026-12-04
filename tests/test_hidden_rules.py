import json
import sqlite3
from collections import Counter

import pytest
from pydantic import ValidationError

from expander import model_cli
from expander.database import connect, inspect
from expander.engine import audit_expansion, build
from expander.examples import create_example
from expander.hidden_rules import HiddenRule, audit_hidden_rules, words
from expander.record_generation import matching_case
from expander.spec import Entity, Generator, Recipe

RULES = ("couples-get-upgrades", "signature-hotels-decline-non-members")


@pytest.fixture(scope="module")
def hotel(tmp_path_factory):
    root = tmp_path_factory.mktemp("hotel")
    source = create_example("hotel-hidden-rules", root / "environment")
    recipe = Recipe.model_validate_json((source / "recipe.json").read_text())
    result = build(source, recipe, root / "builds", allow_model=False)
    return source, recipe, root / "builds" / result["id"], result["report"]


def without_cases(recipe):
    """The same recipe with every conditional case removed: the rules are never planted."""
    data = recipe.model_dump()
    for entity in data["entities"]:
        for gen in entity["generators"].values():
            gen["cases"] = []
    data["hidden_rules"] = []
    return Recipe.model_validate(data)


def test_conditional_generator_validation():
    base = {"kind": "conditional", "values": ["a", "b"], "weights": [1, 1], "inputs": ["x"]}
    Generator(**base, cases=[{"when": {"x": 1}, "weights": [0, 1]}])
    with pytest.raises(ValidationError, match="only test the generator's inputs"):
        Generator(**base, cases=[{"when": {"y": 1}, "weights": [0, 1]}])
    with pytest.raises(ValidationError, match="positive total"):
        Generator(**base, cases=[{"when": {"x": 1}, "weights": [0, 0]}])
    with pytest.raises(ValidationError, match="positive total"):
        Generator(**{**base, "weights": [1]})
    with pytest.raises(ValidationError, match="one to five distinct inputs"):
        Generator(**{**base, "inputs": []})
    with pytest.raises(ValidationError, match="Only conditional generators take cases"):
        Generator(kind="choice", values=["a"], cases=[{"when": {"x": 1}, "weights": [1]}])
    with pytest.raises(ValidationError, match="Only derived and conditional"):
        Generator(kind="choice", values=["a"], inputs=["x"])
    with pytest.raises(ValidationError, match="Cyclic"):
        Entity(
            table="t",
            target_count=1,
            generators={
                "a": Generator(**{**base, "inputs": ["b"]}),
                "b": Generator(**{**base, "inputs": ["a"]}),
            },
        )


def test_hidden_rule_validation():
    rule = {
        "id": "r",
        "statement": "s",
        "table": "t",
        "when": [{"field": "a", "equals": 1}],
        "effect": {"field": "b", "equals": 1},
        "share_when": 0.5,
        "share_otherwise": 0.1,
        "disclosure": [["a", "b"]],
        "rationale": "r",
    }
    HiddenRule(**rule)
    with pytest.raises(ValidationError, match="equal shares"):
        HiddenRule(**{**rule, "share_otherwise": 0.5})
    with pytest.raises(ValidationError, match="single words"):
        HiddenRule(**{**rule, "disclosure": [["two words"]]})
    with pytest.raises(ValidationError, match="effect field"):
        HiddenRule(**{**rule, "when": [{"field": "b", "equals": 0}]})
    assert words("Couples were UPGRADED") == {"couple", "were", "upgraded"}


def test_hotel_build_plants_discoverable_hidden_rules(hotel):
    _, _, out, report = hotel
    audit = report["hidden_rules"]
    assert audit["passed"] and [r["id"] for r in audit["rules"]] == list(RULES)
    couples, signature = audit["rules"]
    assert couples["planted"]["when"]["rows"] > 500 and couples["discoverable"]["z"] > 10
    # An always/never rule is exact: every qualifying booking is declined and no other is.
    assert signature["planted"]["when"]["observed_share"] == 1.0
    assert signature["planted"]["otherwise"]["effect_rows"] == 0
    assert all(r["hidden"]["agent_files"] == ["docs.md", "tools.json"] for r in audit["rules"])
    private = json.loads((out / "hidden_rules.json").read_text())
    assert [r["id"] for r in private["rules"]] == list(RULES)
    assert "hidden_rules.json" in report["private_files"]
    with connect(out / "clean.sqlite", True) as db:
        declined = db.execute("""SELECT count(*) FROM bookings b JOIN hotels h ON h.id=b.hotel_id
            JOIN guests g ON g.id=b.guest_id WHERE b.status='declined'
            AND NOT (h.tier='signature' AND g.loyalty='none')""").fetchone()[0]
        upgraded_declined = db.execute(
            "SELECT count(*) FROM bookings WHERE status='declined' AND room_upgraded=1"
        ).fetchone()[0]
    assert declined == 0 and upgraded_declined == 0


def test_matching_case_explains_every_generated_conditional_value(hotel):
    _, recipe, out, _ = hotel
    bookings = next(e for e in recipe.entities if e.table == "bookings")
    status, upgraded = bookings.generators["status"], bookings.generators["room_upgraded"]
    used = Counter()
    with connect(out / "clean.sqlite", True) as db:
        rows = db.execute("""SELECT b.status, b.room_upgraded, g.party_type, g.loyalty, h.tier
            FROM bookings b JOIN guests g ON g.id = b.guest_id JOIN hotels h ON h.id = b.hotel_id
            WHERE b.id > 16""").fetchall()
    for row in rows:
        raw = {
            "hotel_tier": row["tier"],
            "guest_loyalty": row["loyalty"],
            "guest_party": row["party_type"],
            "status": row["status"],
        }
        for name, gen in (("status", status), ("room_upgraded", upgraded)):
            index = matching_case(gen, raw)
            weights = gen.weights if index is None else gen.cases[index].weights
            # Every stored value had a nonzero weight under the case the generator used.
            assert weights[gen.values.index(row[name])] > 0
            used[name, index] += 1
    # Declined bookings match the first room_upgraded case before the couples cases, and
    # every case, including the loyalty cases around the planted couples effect, is used.
    assert used["room_upgraded", 0] == sum(r["status"] == "declined" for r in rows)
    assert set(used) == {("status", 0), ("status", None)} | {
        ("room_upgraded", index) for index in [*range(len(upgraded.cases)), None]
    }


def test_unplanted_control_fails_the_hidden_rule_audit(hotel, tmp_path):
    source, recipe, _, _ = hotel
    control = build(source, without_cases(recipe), tmp_path, allow_model=False)
    result = audit_expansion(source, recipe, tmp_path / control["id"] / "clean.sqlite")
    hidden = result["hidden_rules"]
    assert not result["hard_pass"] and hidden["failed"] == list(RULES)
    couples, signature = hidden["rules"]
    assert not couples["planted"]["when"]["passed"] and not couples["discoverable"]["passed"]
    assert not signature["planted"]["when"]["passed"]
    assert couples["hidden"]["passed"]


def test_rule_wording_in_agent_text_fails_the_hidden_check(hotel, tmp_path):
    source, recipe, out, _ = hotel
    leaked = tmp_path / "leaked"
    leaked.mkdir()
    (leaked / "docs.md").write_text(
        (source / "docs.md").read_text() + "Front desks often upgrade couples.\n"
    )
    (leaked / "tools.json").write_text(
        json.dumps({"tools": [{"description": "Signature hotels require loyalty members"}]})
    )
    with connect(out / "clean.sqlite", True) as db, connect(source / "seed.sqlite", True) as seed:
        result = audit_hidden_rules(db, seed, recipe.hidden_rules, leaked)
    assert result["failed"] == list(RULES)
    sources = [r["hidden"]["disclosures"][0]["source"] for r in result["rules"]]
    assert sources == ["docs.md", "tools.json"]
    # A stored text value is agent-visible too.
    copy = tmp_path / "text.sqlite"
    copy.write_bytes((out / "clean.sqlite").read_bytes())
    with sqlite3.connect(copy) as db:
        db.execute("UPDATE guests SET name='Couples get an upgrade' WHERE id=1")
    with connect(copy, True) as db, connect(source / "seed.sqlite", True) as seed:
        result = audit_hidden_rules(db, seed, recipe.hidden_rules[:1], source)
    assert result["rules"][0]["hidden"]["disclosures"][0]["source"] == "guests.name"


def test_unconfirmed_hidden_rule_blocks_the_build(hotel, tmp_path):
    source, recipe, _, _ = hotel
    data = recipe.model_dump()
    data["hidden_rules"][0]["confirmed"] = False
    with pytest.raises(ValueError, match="couples-get-upgrades: not confirmed"):
        build(source, Recipe.model_validate(data), tmp_path, allow_model=False)
    assert not any(tmp_path.iterdir())


def test_mess_cannot_touch_a_measured_field(hotel):
    _, recipe, _, _ = hotel
    data = recipe.model_dump()
    data.update(mess_rate=0.1, mess_targets=["bookings.status"])
    with pytest.raises(ValidationError, match="hidden rule measures"):
        Recipe.model_validate(data)


def test_recommendations_cannot_plant_or_confirm_rules(hotel, tmp_path, monkeypatch):
    from expander.recipe import recommend

    source, recipe, _, _ = hotel
    proposed = recipe.model_copy(deep=True)
    proposed.coverage = Recipe.model_validate(
        {
            "entities": [e.model_dump() for e in recipe.entities],
            "coverage": [
                {
                    "id": "status",
                    "description": "status",
                    "feature": {"kind": "fields", "table": "bookings", "fields": ["status"]},
                    "policy": "seed_frequency",
                    "evidence": "model",
                    "confirmed": True,
                }
            ],
        }
    ).coverage
    monkeypatch.setattr(model_cli, "call", lambda *a, **k: proposed)
    planned = recommend(inspect(source / "seed.sqlite"), log_dir=tmp_path)
    assert planned.hidden_rules == []
    assert [b.confirmed for b in planned.coverage] == [False]


def test_demo_separates_agent_files_from_ground_truth(tmp_path):
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "scripts/demo_hidden_rules.py"
    spec = importlib.util.spec_from_file_location("demo_hidden_rules", path)
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)
    summary = demo.run(tmp_path)
    agent = sorted(p.name for p in (tmp_path / "handoff/agent").iterdir())
    truth = sorted(p.name for p in (tmp_path / "handoff/ground_truth").iterdir())
    assert agent == ["clean.sqlite", "docs.md", "tools.json"]
    assert truth == ["hidden_rules.json", "instances.json"]
    instances = json.loads((tmp_path / "handoff/ground_truth/instances.json").read_text())
    declined = instances["signature-hotels-decline-non-members"]
    assert len(declined) == 20 and all(item["effect_holds"] for item in declined)
    curve = summary["detection_curves"]["couples-get-upgrades"]
    assert curve[0]["detected_fraction"] < curve[-1]["detected_fraction"] == 1.0
