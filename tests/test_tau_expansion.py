import copy

import pytest

from expander.tau_expansion import audit, merge, money


def user(domain):
    value = {
        "user_id": "new-user",
        "name": {"first_name": "Ada", "last_name": "Lake"},
        "address": {"zip": "12345"},
        "email": "ada.lake@example.org",
        "payment_methods": {
            "new-card": {"id": "new-card", "source": "credit_card", "last_four": "1234"}
        },
    }
    value["orders" if domain == "retail" else "reservations"] = ["new-record"]
    if domain == "airline":
        value["dob"] = "1990-01-01"
    return value


@pytest.fixture
def retail():
    item = {
        "product_id": "p",
        "item_id": "v",
        "name": "Shirt",
        "options": {"color": "blue"},
        "price": 12.34,
    }
    original = {
        "users": {},
        "orders": {},
        "products": {
            "p": {"name": "Shirt", "variants": {"v": {"options": item["options"], "price": 12.34}}}
        },
    }
    new_user = user("retail")
    additions = {
        "products": {},
        "users": {"new-user": new_user},
        "orders": {
            "new-record": {
                "order_id": "new-record",
                "user_id": "new-user",
                "address": new_user["address"],
                "items": [item],
                "status": "pending",
                "fulfillments": [],
                "payment_history": [
                    {
                        "transaction_type": "payment",
                        "amount": 12.34,
                        "payment_method_id": "new-card",
                    }
                ],
            }
        },
    }
    return original, additions


@pytest.fixture
def airline():
    flight = {
        "flight_number": "new-flight",
        "origin": "JFK",
        "destination": "LAX",
        "scheduled_departure_time_est": "10:00:00",
        "scheduled_arrival_time_est": "15:00:00",
        "dates": {
            "2024-05-20": {
                "status": "available",
                "prices": {"economy": 100, "business": 300, "basic_economy": 80},
                "available_seats": {"economy": 10, "business": 2, "basic_economy": 5},
            }
        },
    }
    original = {
        "users": {},
        "reservations": {},
        "flights": {"old": {"origin": "JFK", "destination": "LAX"}},
    }
    additions = {
        "users": {"new-user": user("airline")},
        "flights": {"new-flight": flight},
        "reservations": {
            "new-record": {
                "reservation_id": "new-record",
                "user_id": "new-user",
                "origin": "JFK",
                "destination": "LAX",
                "flight_type": "one_way",
                "cabin": "economy",
                "status": None,
                "flights": [
                    {
                        "flight_number": "new-flight",
                        "origin": "JFK",
                        "destination": "LAX",
                        "date": "2024-05-20",
                        "price": 100,
                    }
                ],
                "passengers": [{"dob": "1990-01-01"}],
                "created_at": "2024-05-15T10:00:00",
                "total_baggages": 2,
                "nonfree_baggages": 1,
                "insurance": "yes",
                "payment_history": [{"payment_id": "new-card", "amount": 180}],
            }
        },
    }
    return original, additions


@pytest.mark.parametrize("fixture,domain", [("retail", "retail"), ("airline", "airline")])
def test_valid_expansion_does_not_mutate_inputs(request, fixture, domain):
    original, additions = request.getfixturevalue(fixture)
    before = copy.deepcopy((original, additions))
    assert audit(original, additions, domain)["passed"]
    assert (original, additions) == before
    expanded = merge(original, additions)
    expanded["users"]["new-user"]["email"] = "changed"
    assert additions["users"]["new-user"]["email"] != "changed"


def test_existing_records_cannot_be_overwritten(retail):
    original, additions = retail
    additions["products"] = copy.deepcopy(original["products"])
    with pytest.raises(ValueError, match="collide"):
        merge(original, additions)


def test_broken_ownership_and_payment_are_detected(retail):
    original, additions = retail
    additions["users"]["new-user"]["orders"] = []
    additions["orders"]["new-record"]["payment_history"][0]["amount"] = 1
    result = audit(original, additions, "retail")
    assert not result["passed"]
    assert any("ownership" in error for error in result["errors"])
    assert any("total mismatch" in error for error in result["errors"])


def test_refund_must_use_original_payment_method(retail):
    original, additions = retail
    u = additions["users"]["new-user"]
    u["payment_methods"]["other-card"] = {
        "id": "other-card",
        "source": "credit_card",
        "last_four": "4321",
    }
    order = additions["orders"]["new-record"]
    order.update(status="cancelled", cancel_reason="ordered by mistake")
    order["payment_history"].append(
        {"transaction_type": "refund", "amount": 12.34, "payment_method_id": "other-card"}
    )
    result = audit(original, additions, "retail")
    assert any("original methods" in error for error in result["errors"])


def test_catalog_hallucination_is_rejected(retail):
    original, additions = retail
    additions["orders"]["new-record"]["items"][0]["item_id"] = "invented"
    assert not audit(original, additions, "retail")["passed"]


def test_airline_fees_and_references_are_checked(airline):
    original, additions = airline
    row = additions["reservations"]["new-record"]
    row["payment_history"][0]["amount"] = 100
    assert not audit(original, additions, "airline")["passed"]
    row["flights"][0]["flight_number"] = "missing"
    assert not audit(original, additions, "airline")["passed"]


def test_negative_seats_are_rejected(airline):
    original, additions = airline
    additions["flights"]["new-flight"]["dates"]["2024-05-20"]["available_seats"]["economy"] = -1
    assert not audit(original, additions, "airline")["passed"]


@pytest.mark.parametrize("amount", ["NaN", "Infinity", -1, "1.001"])
def test_invalid_money_is_rejected(amount):
    with pytest.raises(ValueError):
        money(amount)


def test_unavailable_catalog_variant_is_rejected(retail):
    original, additions = retail
    original["products"]["p"]["variants"]["v"]["available"] = False
    result = audit(original, additions, "retail")
    assert not result["passed"]
    assert any("Unavailable catalog variant" in error for error in result["errors"])


def test_airline_money_check_uses_cents_without_float_rounding_errors(airline):
    original, additions = airline
    reservation = additions["reservations"]["new-record"]
    reservation["passengers"] = [{"dob": "1990-01-01"}] * 3
    reservation["insurance"] = "no"
    reservation["total_baggages"] = 0
    reservation["nonfree_baggages"] = 0
    reservation["flights"][0]["price"] = 0.29
    additions["flights"]["new-flight"]["dates"]["2024-05-20"]["prices"]["economy"] = 0.29
    reservation["payment_history"][0]["amount"] = 0.87
    assert audit(original, additions, "airline")["passed"]


def test_repeated_baskets_require_explicit_policy_and_keep_financial_checks(retail):
    original, additions = retail
    repeated = copy.deepcopy(additions["orders"]["new-record"])
    repeated["order_id"] = "second-record"
    additions["orders"]["second-record"] = repeated
    additions["users"]["new-user"]["orders"].append("second-record")
    assert not audit(original, additions, "retail")["passed"]
    assert audit(original, additions, "retail", unique_baskets=False)["passed"]
    repeated["payment_history"][0]["amount"] += 1
    assert not audit(original, additions, "retail", unique_baskets=False)["passed"]
