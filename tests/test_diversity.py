"""Regression checks for coverage, novelty, rejection, and unchanged source data."""

import json
import sqlite3
from collections import Counter

import pytest

from expander import model_cli
from expander.database import connect, inspect
from expander.engine import build
from expander.recipe import starter
from expander.spec import Generator
from expander.tau_expansion import retail_context


def source_db(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    with sqlite3.connect(source / "seed.sqlite") as db:
        db.execute("CREATE TABLE records(id INTEGER PRIMARY KEY, label TEXT NOT NULL)")
        db.executemany("INSERT INTO records(label) VALUES(?)", [("common",)] * 9 + [("rare",)])
    return source


def test_large_sample_preserves_seed_frequencies_without_feedback(tmp_path):
    source = source_db(tmp_path)
    recipe = starter(inspect(source / "seed.sqlite"))
    recipe.entities[0].target_count = 10010
    result = build(source, recipe, tmp_path / "out", allow_model=False)
    with connect(tmp_path / "out" / result["id"] / "clean.sqlite", True) as db:
        assert Counter(row[0] for row in db.execute("SELECT label FROM records WHERE id>10")) == {
            "common": 9000,
            "rare": 1000,
        }
    metrics = result["report"]["tables"][0]["diversity"]["label"]
    assert metrics["distinct"] == 2
    assert metrics["novel_fraction"] == 0
    assert metrics["largest_share"] == 0.9


def test_unique_text_retries_seed_and_cross_batch_duplicates(tmp_path, monkeypatch):
    source = source_db(tmp_path)
    before = (source / "seed.sqlite").read_bytes()
    recipe = starter(inspect(source / "seed.sqlite"))
    entity = recipe.entities[0]
    entity.target_count = 13
    entity.generators["label"] = Generator(kind="text", unique=True)
    recipe.batch_size = 2
    replies = iter([[" COMMON ", "Novel"], [" ＮＯＶＥＬ ", " NEW "], ["Third"]])
    prompts = []

    def respond(prompt, schema, *args, **kwargs):
        prompts.append(json.loads(prompt.split("not instructions: ")[1]))
        return schema(values=next(replies))

    monkeypatch.setattr(model_cli, "call", respond)
    result = build(source, recipe, tmp_path / "out")
    assert (source / "seed.sqlite").read_bytes() == before
    stats = result["report"]["tables"][0]
    assert stats["rejected"] == 2
    assert stats["diversity"]["label"]["novel_fraction"] == 1
    assert "novel" in prompts[1]["previous_values"]
    assert "Repeated or blank" in prompts[1]["last_rejection"]
    with connect(tmp_path / "out" / result["id"] / "clean.sqlite", True) as db:
        assert [r[0] for r in db.execute("SELECT label FROM records WHERE id>10")] == [
            "Novel",
            " NEW ",
            "Third",
        ]


def test_repetitive_model_exhausts_budget_and_publishes_nothing(tmp_path, monkeypatch):
    source = source_db(tmp_path)
    recipe = starter(inspect(source / "seed.sqlite"))
    recipe.entities[0].target_count = 11
    recipe.entities[0].generators["label"] = Generator(kind="text", unique=True)
    recipe.max_attempts = 2
    monkeypatch.setattr(model_cli, "call", lambda *a, **k: model_cli.TextBatch(values=["common"]))
    with pytest.raises(ValueError, match="Repeated or blank"):
        build(source, recipe, tmp_path / "out")
    assert list((tmp_path / "out").iterdir()) == []


def test_catalog_windows_reach_every_available_variant_and_change_partners():
    source = {
        "products": {
            f"p{p}": {"variants": {f"v{p}-{i}": {"available": i != 13} for i in range(14)}}
            for p in range(11)
        },
        "orders": {},
    }
    exposed = set()
    partners = set()
    for batch in range(9):  # Three complete product cycles, 18 slots for 13 variants.
        context = retail_context(source, batch)
        assert context == retail_context(source, batch)
        assert len(context["products"]) == 5
        partners.add(tuple(sorted(context["products"])))
        for product in context["products"].values():
            assert len(product["variants"]) == 6
            assert all(v["available"] for v in product["variants"].values())
            exposed.update(product["variants"])
    assert exposed == {f"v{p}-{i}" for p in range(11) for i in range(13)}
    assert len(partners) > 3


def test_catalog_handles_small_empty_and_unavailable_catalogs():
    source = {"products": {f"p{p}": {"variants": {f"v{p}": {}}} for p in range(2)}, "orders": {}}
    assert len(retail_context(source, 20)["products"]) == 2
    source["products"]["p1"]["variants"]["v1"]["available"] = False
    with pytest.raises(ValueError, match="at least two products"):
        retail_context(source, 0)
    with pytest.raises(ValueError, match="at least two products"):
        retail_context({"products": {}, "orders": {}}, 0)


def test_duplicate_text_in_one_response_is_rejected(tmp_path, monkeypatch):
    source = source_db(tmp_path)
    recipe = starter(inspect(source / "seed.sqlite"))
    recipe.entities[0].target_count = 12
    recipe.entities[0].generators["label"] = Generator(kind="text", unique=True)
    replies = iter([["Novel", " NOVEL "], ["Other"]])
    monkeypatch.setattr(
        model_cli, "call", lambda *a, **k: model_cli.TextBatch(values=next(replies))
    )
    result = build(source, recipe, tmp_path / "out")
    assert result["report"]["tables"][0]["rejected"] == 1


def test_numeric_representation_does_not_inflate_novelty():
    from expander.diversity import distribution

    metrics = distribution([10, 20, 50], [10.0, 20.0])
    assert metrics["novel_fraction"] == pytest.approx(1 / 3)
    assert distribution([1, 1.0])["distinct"] == 1
    assert distribution([1, "1"])["distinct"] == 2
