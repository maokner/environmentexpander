import copy

import pytest

from expander.benchmark_quality import basket_signature, quality_report
from expander.retail_generation import generate_retail, validate_generated
from expander.retail_identity import DOMAINS, FORMATS, classify_email, varied_email


def seed_data():
    data = {
        "users": {},
        "orders": {},
        "products": {
            "p": {
                "product_id": "p",
                "name": "Test product",
                "variants": {
                    f"i{i}": {
                        "item_id": f"i{i}",
                        "options": {"style": f"variant-{i}"},
                        "price": 10 + i,
                        "available": True,
                    }
                    for i in range(30)
                },
            }
        },
    }
    for index in range(3):
        data["users"][f"u{index}"] = {
            "name": {
                "first_name": ["Alex", "Blair", "Casey"][index],
                "last_name": ["Smith", "Jones", "Lee"][index],
            },
            "email": f"seed{index}@example.com",
            "address": {
                "address1": "10 Main Street",
                "address2": "",
                "city": "Test city",
                "state": "CA",
                "country": "USA",
                "zip": "12345",
            },
            "payment_methods": {
                f"gift_card_{index}": {
                    "id": f"gift_card_{index}",
                    "source": "gift_card",
                    "balance": 5,
                }
            },
            "orders": [],
        }
    for index, status in enumerate(("pending", "delivered", "cancelled")):
        owner = f"u{index % 2}"
        user = data["users"][owner]
        items = [
            {
                "product_id": "p",
                "item_id": f"i{i}",
                "name": "Test product",
                "price": 10 + i,
                "options": {"style": f"variant-{i}"},
            }
            for i in range(index + 1)
        ]
        payment = next(iter(user["payment_methods"]))
        history = [
            {
                "transaction_type": "payment",
                "amount": sum(i["price"] for i in items),
                "payment_method_id": payment,
            }
        ]
        if status == "cancelled":
            history.append({**history[0], "transaction_type": "refund"})
        order = {
            "order_id": f"o{index}",
            "user_id": owner,
            "status": status,
            "address": copy.deepcopy(user["address"]),
            "items": items,
            "payment_history": history,
            "fulfillments": [
                {"tracking_id": ["seed-tracking"], "item_ids": [i["item_id"] for i in items]}
            ]
            if status == "delivered"
            else [],
        }
        data["orders"][order["order_id"]] = order
        user["orders"].append(order["order_id"])
    return data


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_generation_is_coherent_preserves_seed_and_creates_real_new_choices(seed):
    original = seed_data()
    before = copy.deepcopy(original)
    expanded, manifest = generate_retail(original, ["new1", "new2", "new3"], seed)
    assert original == before
    assert manifest["validation"]["errors"] == {}
    q = quality_report(original, expanded)
    assert q["preservation_rate"] == 1
    assert q["novel_basket_rate"] == 1 and q["duplicate_basket_rate"] == 0
    assert q["status_total_variation_distance"] == 0
    assert q["basket_size_total_variation_distance"] == 0
    assert q["orders_per_user_total_variation_distance"] == 0
    assert q["tracking"]["expanded"]["identifiers_shared_across_orders"] == 0
    assert q["relationship_violation_totals"]["expanded"] == 0
    assert generate_retail(original, ["new1", "new2", "new3"], seed) == (expanded, manifest)
    added = q["customer_diversity"]["generated"]
    assert added["email_domain_count"] == 3
    assert added["email_format_count"] == 3
    assert added["duplicate_emails"] == added["invalid_emails"] == 0
    assert added["geographic_groups"] == q["customer_diversity"]["original"]["geographic_groups"]
    assert added["payment_types"] == q["customer_diversity"]["original"]["payment_types"]


def test_email_variation_covers_formats_handles_accents_and_resolves_collisions():
    import random

    rng, used = random.Random(7), set()
    name = {"first_name": "Zoë", "last_name": "O'Neill"}
    for domain in DOMAINS:
        for style in FORMATS:
            for _ in range(3):
                address = varied_email(name, domain, style, used, rng)
                user = {"name": name, "email": address}
                assert classify_email(user)["format"] == style
                assert classify_email(user)["domain"] == domain
    assert len(used) == len(DOMAINS) * len(FORMATS) * 3
    suffixes = [classify_email({"name": name, "email": e})["numeric_suffix"] for e in used]
    assert any(suffixes) and not all(suffixes)
    assert classify_email({"email": "broken@@domain"})["format"] == "invalid"
    assert classify_email({"email": "@domain.com"})["format"] == "invalid"
    assert classify_email({"email": "arbitrary@gmail.com", "name": name})["format"] == "other"


def test_business_choice_novelty_ignores_cosmetic_changes():
    original = seed_data()["orders"]["o1"]
    changed = copy.deepcopy(original)
    changed["order_id"] = "different"
    changed["status"] = "pending"
    changed["items"].reverse()
    for item in changed["items"]:
        item["price"] += 100
        item["item_id"] = "different"
    assert basket_signature(changed) == basket_signature(original)
    changed["items"][0]["options"]["style"] = "different"
    assert basket_signature(changed) != basket_signature(original)


def test_validation_rejects_corrupt_prices_funding_and_shipping():
    original = seed_data()
    expanded, manifest = generate_retail(original, ["new1", "new2", "new3"])
    added = [o for key, o in expanded["orders"].items() if key not in original["orders"]]
    delivered = next(o for o in added if o["status"] == "delivered")
    delivered["items"][0]["price"] = 999
    delivered["fulfillments"] = []
    for key in manifest["opening_gift_balances"]:
        manifest["opening_gift_balances"][key] = 0
    errors = validate_generated(original, expanded, manifest)["errors"]
    assert errors["payment_total"] and errors["catalog_mismatch"] and errors["shipment_coverage"]
    assert errors["gift_card_ledger"] and errors["gift_card_overdraft"]


def test_generation_rejects_invalid_cohort_and_empty_catalog():
    original = seed_data()
    with pytest.raises(ValueError, match="new and unique"):
        generate_retail(original, ["u0", "new1", "new2"])
    for variant in original["products"]["p"]["variants"].values():
        variant["available"] = False
    with pytest.raises(ValueError, match="available variants"):
        generate_retail(original, ["new1", "new2", "new3"])


def test_generation_rejects_too_few_variants_without_hanging():
    original = seed_data()
    for key, variant in original["products"]["p"]["variants"].items():
        variant["available"] = key == "i0"
    with pytest.raises(ValueError, match="too few distinct"):
        generate_retail(original, ["new1", "new2", "new3"])


def test_audit_rejects_refund_to_different_payment_method():
    original = seed_data()
    expanded, manifest = generate_retail(original, ["new1", "new2", "new3"])
    order = next(
        o
        for key, o in expanded["orders"].items()
        if key not in original["orders"] and o["status"] == "cancelled"
    )
    order["payment_history"][-1]["payment_method_id"] = "different-card"
    assert validate_generated(original, expanded, manifest)["errors"]["refund_routing"] == 1


def test_audit_rejects_reused_tracking():
    original = seed_data()
    expanded, manifest = generate_retail(original, ["new1", "new2", "new3"])
    order = next(
        o
        for key, o in expanded["orders"].items()
        if key not in original["orders"] and o["status"] == "delivered"
    )
    order["fulfillments"][0]["tracking_id"] = ["seed-tracking"]
    assert validate_generated(original, expanded, manifest)["errors"]["tracking_reuse"] == 1


def test_upstream_user_ids_filtered_payments_and_globally_novel_names():
    from expander.customer_identity import placeholder_domain

    original = seed_data()
    for key, user in original["users"].items():
        user["user_id"] = key
    original["users"]["u0"]["payment_methods"]["seed-card"] = {
        "id": "seed-card",
        "source": "credit_card",
        "brand": "visa",
        "last_four": "1234",
    }
    keys = ["new1", "new2", "new3"]
    expanded, manifest = generate_retail(original, keys, seed=23, payment_sources=("credit_card",))
    seed_names = {
        (u["name"]["first_name"], u["name"]["last_name"]) for u in original["users"].values()
    }
    new_names = []
    for key in keys:
        user = expanded["users"][key]
        assert user["user_id"] == key
        assert {p["source"] for p in user["payment_methods"].values()} == {"credit_card"}
        assert not placeholder_domain(user["email"].split("@")[-1])
        pair = (user["name"]["first_name"], user["name"]["last_name"])
        assert pair not in seed_names
        new_names.append(pair)
    assert len(set(new_names)) == len(keys)
    assert manifest["validation"]["errors"] == {}
    assert not manifest["opening_gift_balances"]


def test_finite_name_vocabulary_fails_before_generation_when_exhausted():
    original = seed_data()
    for user in original["users"].values():
        user["name"]["first_name"] = "Alex"
    with pytest.raises(ValueError, match="name vocabulary"):
        generate_retail(original, ["new1", "new2", "new3"])
