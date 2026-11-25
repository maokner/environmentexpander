import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from expander.coverage import Behavior, evaluate
from expander.retail_coverage import load_behaviors, retail_coverage
from expander.retail_generation import generate_retail, validate_generated
from expander.tau_expansion import audit

ROOT = Path(__file__).resolve().parents[1]
RECIPE = ROOT / "recipes/retail-release.json"
PINNED = ROOT / "runs/release-20261118/retail"


def behavior(**settings):
    return Behavior.model_validate(
        {
            "id": "b",
            "description": "test behavior",
            "feature": "order.status",
            "policy": "seed_frequency",
            "evidence": "test",
            "confirmed": True,
            **settings,
        }
    )


def test_seed_frequency_reports_expected_and_observed_counts():
    result = evaluate(behavior(), ["a"] * 8 + ["b"] * 2, ["a"] * 80 + ["b"] * 20)
    assert result["passed"]
    rows = {r["category"]: r for r in result["categories"]}
    assert rows["b"]["expected_count"] == 20 and rows["b"]["observed_count"] == 20
    assert rows["b"]["allowed_deviation"] == pytest.approx(4 * (100 * 0.2 * 0.8) ** 0.5)


def test_seed_frequency_rejects_vanished_and_unseen_categories():
    vanished = evaluate(behavior(), ["a"] * 8 + ["b"] * 2, ["a"] * 1000)
    assert not vanished["passed"]
    assert any(f.startswith("b: expected 200.0") for f in vanished["failures"])
    unseen = evaluate(behavior(), ["a"] * 10, ["a"] * 99 + ["c"])
    # A category held by every seed record has zero allowed deviation.
    assert unseen["failures"] == [
        "a: expected 100.0 +/- 0.0, observed 99",
        "c: 1 generated, absent from the reviewed expectation",
    ]


def test_minimum_and_departure_policies_need_explicit_review():
    minimum = behavior(policy="minimum", minimums=[{"category": "rare", "count": 3}])
    assert not evaluate(minimum, ["rare"], ["rare", "rare", "x"])["passed"]
    assert evaluate(minimum, ["rare"], ["rare"] * 3)["passed"]
    with pytest.raises(ValidationError, match="rationale"):
        behavior(policy="departure", shares=[{"category": "a", "share": 1}])
    with pytest.raises(ValidationError, match="sum to one"):
        behavior(policy="departure", rationale="r", shares=[{"category": "a", "share": 0.5}])
    departure = behavior(
        policy="departure",
        rationale="reviewed",
        shares=[{"category": "split", "share": 0.2}, {"category": "single", "share": 0.8}],
    )
    result = evaluate(departure, ["single"] * 10, ["split"] * 20 + ["single"] * 80)
    assert result["passed"] and result["categories"][1]["seed_count"] == 0


def test_unconfirmed_behavior_never_passes():
    unreviewed = behavior(confirmed=False)
    assert not evaluate(unreviewed, ["a"], ["a"])["passed"]


def retail_seed():
    """Three customers: alternate shipping, a gift card, and a seed-style cancellation."""
    variants = {
        f"i{i}": {
            "item_id": f"i{i}",
            "options": {"style": str(i)},
            "price": 10 + i,
            "available": True,
        }
        for i in range(40)
    }
    data = {
        "users": {},
        "orders": {},
        "products": {"p": {"product_id": "p", "name": "Product", "variants": variants}},
    }
    homes = [
        ("1 Elm Street", "Austin", "TX", "78701"),
        ("2 Oak Street", "Dallas", "TX", "75201"),
        ("3 Pine Street", "Denver", "CO", "80202"),
    ]
    for index, (street, city, state, zip_code) in enumerate(homes):
        data["users"][f"u{index}"] = {
            "user_id": f"u{index}",
            "name": {"first_name": ["Alex", "Blair", "Casey"][index], "last_name": "Seed"},
            "email": f"u{index}@example.com",
            "address": {
                "address1": street,
                "address2": "Suite 1",
                "city": city,
                "country": "USA",
                "state": state,
                "zip": zip_code,
            },
            "payment_methods": {
                f"gift_card_{index}": {
                    "id": f"gift_card_{index}",
                    "source": "gift_card",
                    "balance": 5,
                },
                f"paypal_{index}": {"id": f"paypal_{index}", "source": "paypal"},
            },
            "orders": [],
        }
    plan = [
        ("u0", "pending", 2, "gift_card_0", ("9 Bay Road", "Denver", "CO", "80202")),
        ("u0", "delivered", 3, "paypal_0", None),
        ("u1", "cancelled", 1, "gift_card_1", None),
        ("u2", "processed", 4, "paypal_2", ("8 Hill Road", "Denver", "CO", "80203")),
    ]
    for index, (user_id, status, size, method, ship) in enumerate(plan):
        user = data["users"][user_id]
        items = [
            {
                "product_id": "p",
                "item_id": f"i{index * 5 + i}",
                "name": "Product",
                "price": 10 + index * 5 + i,
                "options": {"style": str(index * 5 + i)},
            }
            for i in range(size)
        ]
        address = copy.deepcopy(user["address"])
        if ship:
            address.update(address1=ship[0], city=ship[1], state=ship[2], zip=ship[3])
        total = sum(i["price"] for i in items)
        history = [{"transaction_type": "payment", "amount": total, "payment_method_id": method}]
        if status == "cancelled":
            history.append({**history[0], "transaction_type": "refund"})
        order = {
            "order_id": f"o{index}",
            "user_id": user_id,
            "status": status,
            "address": address,
            "items": items,
            "payment_history": history,
            "fulfillments": []
            if status == "pending"
            else [{"tracking_id": [f"t{index}"], "item_ids": [i["item_id"] for i in items]}],
        }
        data["orders"][order["order_id"]] = order
        user["orders"].append(order["order_id"])
    return data


NAMES = {
    "first_names": ["Ada", "Bo", "Cy", "Di", "Ed", "Flo", "Gus", "Hal", "Ivy", "Jo"],
    "last_names": ["Ames", "Birch", "Cole", "Drake", "Eads", "Fenn", "Gale", "Hart"],
}


def grow(original, keys, seed, **settings):
    return generate_retail(original, keys, seed, name_vocabulary=NAMES, **settings)


def additions(original, expanded):
    return {
        t: {k: v for k, v in rows.items() if k not in original[t]} for t, rows in expanded.items()
    }


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_customer_history_templates_reproduce_seed_behaviors_exactly(seed):
    original = retail_seed()
    before = copy.deepcopy(original)
    keys = [f"new{i}" for i in range(9)]
    expanded, manifest = grow(original, keys, seed, split_shipment_rate=0)
    assert original == before
    assert manifest["complete_template_cycles"] == 3
    added = additions(original, expanded)
    behaviors, _ = load_behaviors(RECIPE)
    chosen = [
        b
        for b in behaviors
        if b.policy == "seed_frequency" and b.id not in {"cancellation-reason"}  # covered below
    ]
    result = retail_coverage(original, added, chosen)
    assert result["passed"], result["failed"]
    shapes = {r["category"]: r["observed_count"] for r in result["behaviors"][0]["categories"]}
    assert shapes == {"other_state": 3, "profile": 6, "same_city_other_street": 3}
    cancelled = [o for o in added["orders"].values() if o["status"] == "cancelled"]
    assert all(o["fulfillments"] and "cancel_reason" not in o for o in cancelled)
    assert audit(original, added, "retail", unique_baskets=False, policy="seed")["passed"]
    pilot = audit(original, added, "retail", unique_baskets=False, policy="pilot")
    kinds = {e.split(":")[0] for e in pilot["errors"]}
    assert {"Order address mismatch", "Pilot disallows retail stored-value payments"} <= kinds


def test_reference_seed_keeps_generated_records_out_of_templates():
    seed = retail_seed()
    first, _ = grow(seed, ["a0", "a1", "a2"], 0, split_shipment_rate=0)
    for order in first["orders"].values():
        if order["user_id"].startswith("a"):
            order["status"] = "pending"
            order["fulfillments"] = []
            order["payment_history"] = order["payment_history"][:1]
    second, manifest = grow(first, ["b0", "b1", "b2"], 1, reference=seed, split_shipment_rate=0)
    statuses = sorted(o["status"] for k, o in second["orders"].items() if o["user_id"][0] == "b")
    assert statuses == sorted(o["status"] for o in seed["orders"].values())
    assert manifest["reference_customers"] == 3


def test_split_shipments_follow_the_declared_rate_only_for_shipped_orders():
    original = retail_seed()
    keys = [f"n{i}" for i in range(60)]
    expanded, _ = grow(original, keys, 4, split_shipment_rate=1)
    for order in additions(original, expanded)["orders"].values():
        if order["status"] in ("processed", "delivered") and len(order["items"]) > 2:
            assert len(order["fulfillments"]) == 2
        else:
            assert len(order["fulfillments"]) <= 1


def test_validation_rejects_malformed_alternate_address_and_partial_cancellation_shipment():
    original = retail_seed()
    expanded, manifest = grow(original, ["n0", "n1", "n2"], 0)
    added = list(additions(original, expanded)["orders"].values())
    alternate = next(o for o in added if o["address"] != expanded["users"][o["user_id"]]["address"])
    alternate["address"]["city"] = " "
    cancelled = next(o for o in added if o["status"] == "cancelled")
    cancelled["fulfillments"][0]["item_ids"].append("not-in-order")
    errors = validate_generated(original, expanded, manifest)["errors"]
    assert errors["shipping_address"] == 1 and errors["shipment_coverage"] == 1


@pytest.mark.skipif(not PINNED.exists(), reason="pinned November 18 release not present")
def test_pinned_release_fails_alternate_shipping_coverage():
    behaviors, _ = load_behaviors(RECIPE)
    original = json.loads((PINNED / "original.json").read_text())
    added = json.loads((PINNED / "additions.json").read_text())
    result = retail_coverage(
        original, added, [b for b in behaviors if b.id == "alternate-shipping-address"]
    )
    rows = {r["category"]: r for r in result["behaviors"][0]["categories"]}
    assert not result["passed"]
    assert rows["profile"]["seed_count"] == 800 and rows["profile"]["observed_count"] == 15000
    assert sum(r["seed_count"] for k, r in rows.items() if k != "profile") == 200
