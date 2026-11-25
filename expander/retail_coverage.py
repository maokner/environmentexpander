"""Known behavioral features of tau2 retail records, selected by reviewed coverage recipes."""

import json
from pathlib import Path

from .coverage import Behavior, evaluate, summarize

ADDRESS_FIELDS = ("address1", "address2", "city", "state", "zip", "country")
SHIPPED = ("processed", "delivered")


def address_shape(order, user):
    """How an order's shipping address differs from the customer's profile address."""
    ship, home = order["address"], user["address"]
    if ship == home:
        return "profile"
    if ship["state"] != home["state"]:
        return "other_state"
    if ship["city"] != home["city"]:
        return "same_state_other_city"
    return "same_city_other_street"


def payment_sources(order, user):
    methods = {t["payment_method_id"] for t in order["payment_history"]}
    sources = sorted(user["payment_methods"].get(m, {}).get("source", "unknown") for m in methods)
    return "+".join(sources) if sources else "none"


def transaction_pattern(order):
    return ",".join(t["transaction_type"] for t in order["payment_history"]) or "none"


def refund_returns_payment(order):
    """A refund returns the exact paid amount to each original method."""
    paid, refunded = {}, {}
    for t in order["payment_history"]:
        target = paid if t["transaction_type"] == "payment" else refunded
        cents = round(t["amount"] * 100)
        target[t["payment_method_id"]] = target.get(t["payment_method_id"], 0) + cents
    return paid == refunded


def _refund(order, user):
    if not any(t["transaction_type"] == "refund" for t in order["payment_history"]):
        return None
    return (order["status"], refund_returns_payment(order))


def _split(order, user):
    if order["status"] not in SHIPPED or len(order["items"]) < 3:
        return None
    return "split" if len(order["fulfillments"]) > 1 else "single"


ORDER_FEATURES = {
    "order.alternate_shipping": lambda o, u: o["address"] != u["address"],
    "order.address_shape": address_shape,
    "order.status_address_shape": lambda o, u: (o["status"], address_shape(o, u)),
    "order.status": lambda o, u: o["status"],
    "order.status_payment_source": lambda o, u: (o["status"], payment_sources(o, u)),
    "order.status_transaction_pattern": lambda o, u: (o["status"], transaction_pattern(o)),
    "order.refund_returns_payment": _refund,
    "order.item_count": lambda o, u: len(o["items"]),
    "order.status_item_count": lambda o, u: (o["status"], len(o["items"])),
    "order.status_has_fulfillment": lambda o, u: (o["status"], bool(o["fulfillments"])),
    "order.cancel_reason": lambda o, u: (
        o.get("cancel_reason") or "absent" if o["status"] == "cancelled" else None
    ),
    "order.split_shipment": _split,
}

USER_FEATURES = {
    "user.order_count": lambda u, orders: len(u["orders"]),
    "user.payment_sources": lambda u, orders: tuple(
        sorted(p["source"] for p in u["payment_methods"].values())
    ),
    # Customers with zero, one, or at least two alternate-address orders.
    "user.alternate_shipping_orders": lambda u, orders: min(
        sum(orders[o]["address"] != u["address"] for o in u["orders"]), 2
    ),
}

FEATURES = sorted(ORDER_FEATURES) + sorted(USER_FEATURES)


def retail_coverage(original, additions, behaviors):
    """Evaluate reviewed behaviors for seed records versus generated additions."""
    users = {**original["users"], **additions["users"]}
    orders = {**original["orders"], **additions["orders"]}
    results = []
    for behavior in behaviors:
        feature = behavior.feature
        if feature in ORDER_FEATURES:
            extract = ORDER_FEATURES[feature]
            seed = [extract(o, users[o["user_id"]]) for o in original["orders"].values()]
            generated = [extract(o, users[o["user_id"]]) for o in additions["orders"].values()]
        elif feature in USER_FEATURES:
            extract = USER_FEATURES[feature]
            seed = [extract(u, orders) for u in original["users"].values()]
            generated = [extract(u, orders) for u in additions["users"].values()]
        else:
            raise ValueError(f"{behavior.id}: unknown retail feature {feature!r}")
        results.append(evaluate(behavior, seed, generated))
    return summarize(results)


def load_behaviors(path):
    recipe = json.loads(Path(path).read_text())
    return [Behavior.model_validate(item) for item in recipe["coverage"]], recipe
