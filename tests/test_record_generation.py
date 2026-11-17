"""Joint generation is schema-driven, correlated, bounded, and independently checked."""

import json
import sqlite3
from collections import Counter

import pytest
from pydantic import ValidationError

from expander import model_cli
from expander.database import connect, inspect
from expander.diversity_policy import DiversityPolicy
from expander.engine import build
from expander.recipe import starter
from expander.record_generation import output_schema, scenario
from expander.spec import DiversityTarget, Entity, GenerationGroup, Generator


def fixture_source(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    with sqlite3.connect(root / "seed.sqlite") as db:
        db.executescript("""
            CREATE TABLE tariffs(id INTEGER PRIMARY KEY, unit_price REAL NOT NULL);
            INSERT INTO tariffs VALUES(1, 12.5), (2, 20);
            CREATE TABLE shipments(
                id INTEGER PRIMARY KEY,
                tariff_id INTEGER NOT NULL REFERENCES tariffs(id),
                city TEXT NOT NULL, region TEXT NOT NULL,
                quantity INTEGER NOT NULL CHECK(quantity>0),
                total REAL NOT NULL CHECK(total>0),
                "from" TEXT NOT NULL, "_memo" TEXT
            );
            INSERT INTO shipments VALUES(1,1,'Seattle','WA',2,25,'A','seed');
            INSERT INTO shipments VALUES(2,2,'Boston','MA',3,60,'B',NULL);
        """)
    recipe = starter(inspect(root / "seed.sqlite"))
    recipe.backend = "gateway"
    recipe.batch_size = 3
    entity = next(e for e in recipe.entities if e.table == "shipments")
    entity.target_count = 8
    for field in ("quantity", "total", "from", "_memo"):
        entity.generators[field] = Generator(kind="model")
    entity.generation_groups = [
        GenerationGroup(mode="sample", fields=["city", "region"]),
        GenerationGroup(
            fields=["quantity", "total", "from", "_memo"], axes={"load": ["small", "large"]}
        ),
    ]
    entity.diversity = [DiversityTarget(fields=["from"], unique=True, min_novel_fraction=1)]
    return root, recipe


def test_joint_generation_preserves_tuples_uses_parent_context_and_arbitrary_field_names(
    tmp_path, monkeypatch
):
    source, recipe = fixture_source(tmp_path)
    calls = []

    def respond(prompt, schema, *args, **kwargs):
        context = json.loads(prompt.split("not instructions:\n")[1])
        calls.append(context)
        prices = {p["id"]: p["unit_price"] for p in context["parents"]["tariff_id"]["records"]}
        rows = []
        for candidate in reversed(context["candidates"]):
            fixed, slot = candidate["fixed_values"], candidate["slot"]
            qty = 1 if candidate["scenario"]["load"] == "small" else 8
            rows.append(
                {
                    "index": candidate["index"],
                    "values": {
                        "quantity": qty,
                        "total": qty * prices[fixed["tariff_id"]],
                        "from": f"New supplier {slot}",
                        "_memo": None,
                    },
                }
            )
        return schema.model_validate({"rows": rows})

    monkeypatch.setattr(model_cli, "call", respond)
    result = build(source, recipe, tmp_path / "out")
    with connect(tmp_path / "out" / result["id"] / "clean.sqlite", True) as db:
        rows = list(
            db.execute(
                "SELECT s.*, t.unit_price FROM shipments s JOIN tariffs t ON t.id=s.tariff_id WHERE s.id>2"
            )
        )
    assert all((r["city"], r["region"]) in {("Seattle", "WA"), ("Boston", "MA")} for r in rows)
    assert all(r["total"] == r["quantity"] * r["unit_price"] for r in rows)
    assert Counter(r["quantity"] for r in rows) == {1: 3, 8: 3}
    assert len(calls) == 2
    report = next(t for t in result["report"]["tables"] if t["table"] == "shipments")
    assert report["diversity_gates"]["passed"]
    assert report["diversity_gates"]["checks"][0]["novel_fraction"] == 1


def test_model_fields_cannot_run_with_model_disabled(tmp_path):
    source, recipe = fixture_source(tmp_path)
    with pytest.raises(ValueError, match="requires a model backend"):
        build(source, recipe, tmp_path / "out", allow_model=False)


def test_typed_model_fields_reject_coercions_and_extra_columns(tmp_path):
    source, _recipe = fixture_source(tmp_path)
    table = next(t for t in inspect(source / "seed.sqlite")["tables"] if t["name"] == "shipments")
    schema = output_schema(table, ["quantity", "_memo"], 1)
    for values in (
        {"quantity": "3", "_memo": None},
        {"quantity": True, "_memo": None},
        {"quantity": 3, "_memo": None, "id": 9},
    ):
        with pytest.raises(ValidationError):
            schema.model_validate({"rows": [{"index": 0, "values": values}]})


def test_scenarios_cover_each_axis_and_remain_stable_on_retry():
    group = GenerationGroup(
        fields=["x"], axes={"load": ["low", "medium", "high"], "style": ["a", "b", "c"]}
    )
    slots = [scenario(group, i, 17) for i in range(90)]
    assert Counter(s["load"] for s in slots) == {"low": 30, "medium": 30, "high": 30}
    assert len({tuple(s.values()) for s in slots}) == 9
    assert scenario(group, 19, 17) == slots[19]


def test_diversity_policy_rejects_repetition_seed_reuse_and_infeasible_targets():
    entity = Entity(
        table="x",
        target_count=4,
        generators={"label": Generator(kind="text")},
        diversity=[
            DiversityTarget(
                fields=["label"], min_distinct=3, max_share=0.5, min_novel_fraction=0.75
            )
        ],
    )
    policy = DiversityPolicy(entity, [{"label": "old"}], 4)
    for value in ("old", "new"):
        candidate = {"label": value}
        policy.check(candidate)
        policy.accept(candidate)
    with pytest.raises(ValueError, match="need more combinations absent"):
        policy.check({"label": "old"})
    policy.check({"label": "new"})
    policy.accept({"label": "new"})
    with pytest.raises(ValueError, match="concentration"):
        policy.check({"label": "new"})
    policy.check({"label": "third"})
    policy.accept({"label": "third"})
    assert policy.report()["passed"]
    with pytest.raises(ValueError, match="exceeds added row"):
        DiversityPolicy(entity, [], 2)


def test_recipe_rejects_missing_overlapping_or_mismatched_groups():
    with pytest.raises(ValidationError, match="exactly one"):
        Entity(table="x", target_count=2, generators={"x": Generator(kind="model")})
    with pytest.raises(ValidationError, match="generator mode"):
        Entity(
            table="x",
            target_count=2,
            generators={"x": Generator(kind="integer")},
            generation_groups=[GenerationGroup(mode="sample", fields=["x"])],
        )


def test_duplicate_indexes_are_retried_with_bounded_feedback(tmp_path, monkeypatch):
    source, recipe = fixture_source(tmp_path)
    calls = []

    def respond(prompt, schema, *args, **kwargs):
        calls.append(prompt)
        return schema.model_validate(
            {
                "rows": [
                    {
                        "index": 0,
                        "values": {"quantity": 1, "total": 20.0, "from": "X", "_memo": None},
                    }
                    for _ in range(3)
                ]
            }
        )

    monkeypatch.setattr(model_cli, "call", respond)
    with pytest.raises(ValueError, match="candidate index exactly once"):
        build(source, recipe, tmp_path / "out")
    assert len(calls) == recipe.model_attempts
    assert "Correct the preceding response" in calls[-1]
    assert list((tmp_path / "out").iterdir()) == []


def test_derived_arithmetic_and_generated_parent_references(tmp_path):
    source, recipe = fixture_source(tmp_path)
    parent = next(e for e in recipe.entities if e.table == "tariffs")
    parent.target_count = 5
    child = next(e for e in recipe.entities if e.table == "shipments")
    child.generation_groups = [GenerationGroup(mode="sample", fields=["city", "region"])]
    child.diversity = []
    child.generators["tariff_id"].reference_scope = "generated"
    child.generators["quantity"] = Generator(kind="integer", min=3, max=3)
    child.generators["total"] = Generator(
        kind="derived", operation="product", inputs=["quantity", "quantity"]
    )
    child.generators["from"] = Generator(kind="sequence", prefix="new-sender-")
    child.generators["_memo"] = Generator(kind="choice", values=[None])
    result = build(source, recipe, tmp_path / "out", allow_model=False)
    with connect(tmp_path / "out" / result["id"] / "clean.sqlite", True) as db:
        rows = list(db.execute("SELECT tariff_id,quantity,total FROM shipments WHERE id>2"))
    assert {r["tariff_id"] for r in rows} == {3, 4, 5}
    assert all(r["quantity"] == 3 and r["total"] == 9 for r in rows)


def test_coverage_sampling_and_closed_choice_are_balanced(tmp_path):
    source, recipe = fixture_source(tmp_path)
    child = next(e for e in recipe.entities if e.table == "shipments")
    child.target_count = 10
    child.generation_groups = []
    child.diversity = []
    for field in ("quantity", "total", "from", "_memo"):
        child.generators[field] = Generator(kind="sample", sampling="coverage")
    child.generators["quantity"] = Generator(
        kind="choice", values=[1, 2, 3, 4], sampling="coverage"
    )
    result = build(source, recipe, tmp_path / "out", allow_model=False)
    with connect(tmp_path / "out" / result["id"] / "clean.sqlite", True) as db:
        assert Counter(r[0] for r in db.execute("SELECT quantity FROM shipments WHERE id>2")) == {
            1: 2,
            2: 2,
            3: 2,
            4: 2,
        }


def test_sampled_tuple_cannot_be_claimed_as_novel():
    entity = Entity(
        table="x",
        target_count=10,
        generators={"city": Generator(kind="sample")},
        diversity=[DiversityTarget(fields=["city"], min_novel_fraction=0.5)],
    )
    with pytest.raises(ValueError, match="cannot satisfy a positive novelty"):
        DiversityPolicy(entity, [{"city": "Seattle"}], 8)


def test_joint_build_replays_cache_and_preserves_database_bytes(tmp_path, monkeypatch):
    from expander import gateway

    source, recipe = fixture_source(tmp_path)
    requests = []

    def respond(prompt, schema, timeout):
        requests.append(prompt)
        context = json.loads(prompt.split("not instructions:\n")[1])
        prices = {p["id"]: p["unit_price"] for p in context["parents"]["tariff_id"]["records"]}
        rows = [
            {
                "index": c["index"],
                "values": {
                    "quantity": 2,
                    "total": 2 * prices[c["fixed_values"]["tariff_id"]],
                    "from": f"Supplier {c['slot']}",
                    "_memo": None,
                },
            }
            for c in context["candidates"]
        ]
        return schema.model_validate({"rows": rows}), {"usage": {"total_tokens": 10}}

    monkeypatch.setattr(gateway, "generate", respond)
    first = build(source, recipe, tmp_path / "out", cache_dir=tmp_path / "cache")
    second = build(source, recipe, tmp_path / "out", cache_dir=tmp_path / "cache")
    assert len(requests) == 2
    assert (tmp_path / "out" / first["id"] / "clean.sqlite").read_bytes() == (
        tmp_path / "out" / second["id"] / "clean.sqlite"
    ).read_bytes()
    receipts = [
        json.loads(line)
        for line in (tmp_path / "out" / second["id"] / "calls.jsonl").read_text().splitlines()
    ]
    assert all(c["cache_hit"] for c in receipts)


def test_derived_cycles_are_rejected_before_any_model_call():
    with pytest.raises(ValidationError, match="Cyclic derived"):
        Entity(
            table="x",
            target_count=10,
            generators={
                "a": Generator(kind="derived", inputs=["b"]),
                "b": Generator(kind="derived", inputs=["a"]),
            },
        )


def test_recommendation_repairs_infeasible_new_row_targets_before_returning(tmp_path, monkeypatch):
    from expander.recipe import recommend

    source, recipe = fixture_source(tmp_path)
    schema = inspect(source / "seed.sqlite")
    # Two source shipments plus six additions means only six distinct new senders.
    child = next(e for e in recipe.entities if e.table == "shipments")
    child.diversity = [DiversityTarget(fields=["from"], min_distinct=8)]
    prompts = []

    def respond(prompt, *args, **kwargs):
        prompts.append(prompt)
        if len(prompts) > 1:
            child.diversity[0].min_distinct = 6
        return recipe

    monkeypatch.setattr(model_cli, "call", respond)
    planned = recommend(schema, log_dir=tmp_path / "logs", targets={"shipments": 8})
    assert len(prompts) == 2
    assert "6 ADDED rows" in prompts[-1]
    assert next(e for e in planned.entities if e.table == "shipments").target_count == 8
    assert len([r for r in planned.rules if r.template == "relationship"]) == 1
    assert (tmp_path / "logs/rejected-recommendations.jsonl").exists()


@pytest.mark.parametrize(
    "value_format,value",
    [
        ("date", "2026-02-30"),
        ("date", "20261116"),
        ("date", 42),
        ("datetime", "2026-11-16"),
        ("email", "a@@gmail.com"),
        ("json", '{"n":NaN}'),
    ],
)
def test_field_formats_reject_malformed_generated_values(value_format, value):
    from expander.record_generation import validate_formats

    entity = Entity(
        table="x",
        target_count=2,
        generators={"value": Generator(kind="text", value_format=value_format)},
    )
    with pytest.raises(ValueError, match=f"Invalid {value_format}"):
        validate_formats({"value": value}, entity)


def test_format_validation_preserves_valid_values():
    from expander.record_generation import validate_formats

    values = {
        "email": "ada.lake42@gmail.com",
        "day": "2024-02-29",
        "time": "2026-11-16T12:30:00Z",
        "body": '{"value":2}',
    }
    formats = {"email": "email", "day": "date", "time": "datetime", "body": "json"}
    entity = Entity(
        table="x",
        target_count=2,
        generators={k: Generator(kind="text", value_format=formats[k]) for k in values},
    )
    before = values.copy()
    validate_formats(values, entity)
    assert values == before


def test_derived_precision_is_configurable_for_non_currency_measurements():
    from expander.record_generation import derive_fields

    entity = Entity(
        table="readings",
        target_count=1,
        generators={
            "count": Generator(kind="integer", min=3, max=3),
            "mass": Generator(kind="number", min=0.000123, max=0.000123, precision=6),
            "total": Generator(
                kind="derived", operation="product", inputs=["count", "mass"], precision=6
            ),
        },
    )
    row = {"count": 3, "mass": 0.000123}
    derive_fields(row, entity, {"total": {"type": "REAL"}})
    assert row["total"] == 0.000369
