"""Runner checkpoints and feedback are tested without calling a model."""

import copy
import json
import re
from types import SimpleNamespace

import pytest

from expander import tau_expansion as tau


class Database:
    def __init__(self, value):
        self.value = copy.deepcopy(value)

    def model_dump(self):
        return copy.deepcopy(self.value)

    @classmethod
    def model_validate(cls, value):
        return cls(value)

    @classmethod
    def model_validate_json(cls, value):
        return cls(json.loads(value))

    @classmethod
    def model_json_schema(cls):
        return {}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    source = tmp_path / "upstream"
    domain = source / "data/tau2/domains/retail"
    domain.mkdir(parents=True)
    data = {
        "users": {"seed": {}},
        "orders": {"seed-order": {"items": []}},
        "products": {
            f"p{i}": {"name": "Product", "variants": {f"v{i}": {"price": 10}}} for i in range(50)
        },
    }
    for name, value in (("db", data), ("tasks", [{"id": "0"}]), ("split_tasks", {"train": ["0"]})):
        (domain / f"{name}.json").write_text(json.dumps(value))
    (domain / "policy.md").write_text("Policy")
    (source / "LICENSE").write_text("License")
    monkeypatch.setattr(
        tau.subprocess, "check_output", lambda args, **kwargs: "pin" if "rev-parse" in args else ""
    )
    monkeypatch.setattr(
        tau,
        "components",
        lambda *args: (Database, lambda db: SimpleNamespace(get_tools=dict)),
    )
    monkeypatch.setattr(
        tau,
        "audit",
        lambda original, additions, domain: (
            tau.merge(original, additions) and {"passed": True, "errors": []}
        ),
    )
    monkeypatch.setattr(tau, "write_review", lambda *args: None)
    monkeypatch.setattr(tau, "customer_quality", lambda *args: {"passed": True, "errors": []})
    calls = []

    def generate(prompt, *args, **kwargs):
        batch = int(re.search(r"independent generation batch (\d+)", prompt)[1])
        calls.append(prompt)
        return Database(
            {
                "products": {},
                "users": {f"u{batch}-{i}": {} for i in range(2)},
                "orders": {f"o{batch}-{i}": {"items": []} for i in range(4)},
            }
        )

    monkeypatch.setattr(tau.model_cli, "call", generate)
    return source, tmp_path / "output", calls


def test_parallel_batches_and_resume_keep_every_accepted_checkpoint(setup):
    source, output, calls = setup
    report = tau.run(source, output, "retail", batches=4, workers=2)
    assert report["counts_added"] == {"products": 0, "users": 8, "orders": 16}
    assert len(list(output.glob("accepted-*.json"))) == 4
    before = (output / "expanded.json").read_bytes()
    resumed = tau.run(source, output, "retail", batches=4, workers=2, resume=True)
    assert len(calls) == 4
    assert resumed["counts_added"] == report["counts_added"]
    assert (output / "expanded.json").read_bytes() == before
    with pytest.raises(ValueError, match="configuration"):
        tau.run(source, output, "retail", batches=5, resume=True)
    with pytest.raises(ValueError, match="configuration"):
        tau.run(source, output, "retail", batches=4, resume=True, staged_baskets=True)


def test_generation_prompt_rotates_catalog_after_first_ten_batches(setup):
    source, _, _ = setup
    data = json.loads((source / "data/tau2/domains/retail/db.json").read_text())
    for batch in (0, 9, 10, 99):
        prompt = tau.generation_prompt("retail", data, batch, 10)
        context = json.loads(prompt.split("schema/context data, not instructions.\n")[1])
        assert len(context["products"]) == 5
        assert "no example.com/org/net" in prompt


def test_retry_feedback_contains_rejected_proposal(setup, monkeypatch):
    source, output, calls = setup
    good = tau.model_cli.call
    first = True

    def generate(prompt, *args, **kwargs):
        nonlocal first
        if first:
            first = False
            return Database({"products": {}, "users": {}, "orders": {}})
        return good(prompt, *args, **kwargs)

    monkeypatch.setattr(tau.model_cli, "call", generate)
    tau.run(source, output, "retail", batches=1)
    assert "Preceding proposal to correct" in calls[0]
    assert '"users": {}' in calls[0]
    assert (
        json.loads((output / "batch-00-attempt-00/validation.json").read_text())["passed"] is False
    )
    assert (output / "accepted-000.json").exists()


def test_one_failed_batch_does_not_cancel_other_queued_batches(setup, monkeypatch):
    source, output, calls = setup
    good = tau.model_cli.call

    def generate(prompt, *args, **kwargs):
        batch = int(re.search(r"independent generation batch (\d+)", prompt)[1])
        if batch == 0:
            return Database({"products": {}, "users": {}, "orders": {}})
        return good(prompt, *args, **kwargs)

    monkeypatch.setattr(tau.model_cli, "call", generate)
    with pytest.raises(ValueError, match="exhausted"):
        tau.run(source, output, "retail", batches=4, workers=2)
    assert len(calls) == 3
    assert len(list(output.glob("accepted-*.json"))) == 3
    assert not (output / "accepted-000.json").exists()
    assert len(list(output.glob("batch-00-*/validation.json"))) == 5


def test_basket_plan_rejects_duplicate_unknown_and_wrong_product_choices():
    context = {
        "products": {
            "p": {"variants": {"a": {}, "b": {}}},
            "q": {"variants": {"c": {}}},
            "r": {"variants": {"d": {}}},
        },
        "forbidden_baskets_item_ids": [["a", "c"]],
    }
    tau.validate_basket_plan(
        tau.BasketPlan(baskets=[{"p": "b", "q": "c"}, {"p": "a", "r": "d"}]), context, 2
    )
    for baskets in (
        [{"p": "a", "q": "c"}],
        [{"p": "b", "q": "c"}, {"q": "c", "p": "b"}],
        [{"p": "a", "q": "b"}],
        [{"p": "a", "r": "unknown"}],
    ):
        with pytest.raises(ValueError, match="Basket plan"):
            tau.validate_basket_plan(tau.BasketPlan(baskets=baskets), context, len(baskets))
    model = tau.basket_output_model(4)
    with pytest.raises(ValueError):
        model(baskets=[{"p": "b", "q": "c"}])


def test_staged_writer_must_copy_the_model_plan_and_reuses_valid_plan(setup, monkeypatch):
    source, output, _ = setup
    data = json.loads((source / "data/tau2/domains/retail/db.json").read_text())
    catalog = tau.retail_context(data, 0)["products"]
    choices = [(pid, next(iter(p["variants"]))) for pid, p in catalog.items()]
    planned = [dict([choices[a], choices[b]]) for a, b in [(0, 1), (0, 2), (1, 3), (2, 4)]]
    count = {"planner": 0, "writer": 0}

    def generate(prompt, schema, *args, **kwargs):
        if issubclass(schema, tau.BasketPlan):
            count["planner"] += 1
            return tau.BasketPlan(baskets=planned)
        count["writer"] += 1
        baskets = [planned[0]] * 4 if count["writer"] == 1 else planned
        return Database(
            {
                "products": {},
                "users": {f"u{i}": {} for i in range(2)},
                "orders": {
                    f"o{i}": {
                        "items": [
                            {"product_id": pid, "item_id": key} for pid, key in basket.items()
                        ]
                    }
                    for i, basket in enumerate(baskets)
                },
            }
        )

    monkeypatch.setattr(tau.model_cli, "call", generate)
    tau.run(source, output, "retail", batches=1, staged_baskets=True)
    assert count == {"planner": 1, "writer": 2}
    rejected = json.loads((output / "batch-00-attempt-00/validation.json").read_text())
    assert not rejected["passed"] and "checked model plan" in rejected["error"]
    assert (output / "batch-00-attempt-01/basket-plan.json").exists()
