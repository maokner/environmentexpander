"""Coherent retail expansion using catalog variants, balanced sampling, and strict audits."""

import copy
import json
import random
from collections import Counter
from decimal import Decimal

from .benchmark_quality import basket_signature, quality_report
from .customer_identity import token
from .retail_identity import DOMAINS, FORMATS, varied_email


def cents(value):
    return int((Decimal(str(value)) * 100).quantize(Decimal(1)))


def amount(value):
    return float(Decimal(value) / 100)


class Identifiers:
    def __init__(self, original):
        self.used = set(original["orders"]) | set(original["users"])
        for user in original["users"].values():
            self.used.update(user["payment_methods"])
        for order in original["orders"].values():
            for shipment in order["fulfillments"]:
                self.used.update(shipment["tracking_id"])
        self.counter = Counter()

    def new(self, kind):
        while True:
            self.counter[kind] += 1
            number = self.counter[kind]
            key = (
                f"#W{20_000_000 + number}"
                if kind == "order"
                else str(900_000_000_000 + number)
                if kind == "tracking"
                else f"{kind}_{20_000_000 + number}"
            )
            if key not in self.used:
                self.used.add(key)
                return key


def generate_retail(original, user_keys, seed=0, *, payment_sources=None):
    """Add one seed-sized user cohort and order cohort, preserving every seed record."""
    if len(user_keys) != len(original["users"]):
        raise ValueError("This retail adapter requires one additional seed-sized user cohort")
    if len(set(user_keys)) != len(user_keys) or set(user_keys) & original["users"].keys():
        raise ValueError("Generated user keys must be new and unique")
    rng = random.Random(seed)
    identifiers = Identifiers(original)
    expanded = copy.deepcopy(original)
    profiles = list(original["users"].values())
    profile_deck = profiles.copy()
    address_deck = [u["address"] for u in profiles]
    rng.shuffle(profile_deck)
    rng.shuffle(address_deck)
    first_names = sorted({u["name"]["first_name"] for u in profiles})
    last_names = sorted({u["name"]["last_name"] for u in profiles})
    used_names = {(token(u["name"]["first_name"]), token(u["name"]["last_name"])) for u in profiles}
    capacity = len({token(name) for name in first_names}) * len(
        {token(name) for name in last_names}
    ) - len(used_names)
    if capacity < len(user_keys):
        raise ValueError(
            "Seed name vocabulary cannot supply enough novel full names; use model generation"
        )
    payment_templates = [
        p
        for u in profiles
        for p in u["payment_methods"].values()
        if payment_sources is None or p["source"] in payment_sources
    ]
    if not payment_templates:
        raise ValueError("No source payment methods match the requested payment sources")
    identities = {
        (u["name"]["first_name"], u["name"]["last_name"], u["address"]["zip"]) for u in profiles
    }
    emails = {u["email"].casefold() for u in profiles}
    # Balanced coverage is a presentation corpus choice, not a population estimate.
    domains = [DOMAINS[i % len(DOMAINS)] for i in range(len(user_keys))]
    formats = [FORMATS[i % len(FORMATS)] for i in range(len(user_keys))]
    rng.shuffle(domains)
    rng.shuffle(formats)
    order_counts = [len(u["orders"]) for u in profiles]
    statuses = [o["status"] for o in original["orders"].values()]
    sizes = [len(o["items"]) for o in original["orders"].values()]
    if not sizes or min(sizes) < 1 or sum(order_counts) != len(sizes):
        raise ValueError("Source orders must be nonempty and linked exactly once to their users")
    rng.shuffle(order_counts)
    rng.shuffle(statuses)
    rng.shuffle(sizes)
    product_weights = Counter(
        item["product_id"] for order in original["orders"].values() for item in order["items"]
    )
    variants = {
        key: [v for v in product["variants"].values() if v["available"]]
        for key, product in original["products"].items()
    }
    product_ids = [key for key in product_weights if variants.get(key)]
    if not product_ids:
        raise ValueError("Catalog has no available variants")
    if max(sizes) > len({v["item_id"] for key in product_ids for v in variants[key]}):
        raise ValueError(
            "Catalog has too few distinct available variants for the basket-size quotas"
        )
    catalog_choices = [
        (key, variant, product_weights[key] / len(variants[key]))
        for key in product_ids
        for variant in variants[key]
    ]
    seen_baskets = {basket_signature(order) for order in original["orders"].values()}
    manifest = {
        "version": 5,
        "payment_sources": list(payment_sources) if payment_sources is not None else None,
        "full_names_unique_across_seed_and_generated": True,
        "seed": seed,
        "method": "Catalog-based novel baskets with seed status, basket-size, and orders-per-user quotas; coherent payment and shipment histories; recombined customer names and geographic groups; six email domains and eight name-derived formats with optional random suffixes.",
        "identity_policy": {
            "domains": list(DOMAINS),
            "formats": list(FORMATS),
            "numeric_suffix_probability": 0.35,
            "coverage": "Balanced domain and format coverage, not real-world frequency estimates. Synthetic addresses are data only; no email is sent.",
        },
        "opening_gift_balances": {},
        "rejected_baskets": 0,
    }
    position = 0
    for index, (key, count) in enumerate(zip(user_keys, order_counts, strict=True)):
        user = copy.deepcopy(profile_deck[index])
        user["orders"] = []
        if "user_id" in user:
            user["user_id"] = key
        for _ in range(1000):
            name = {"first_name": rng.choice(first_names), "last_name": rng.choice(last_names)}
            address = copy.deepcopy(address_deck[index])
            identity = (name["first_name"], name["last_name"], address["zip"])
            full_name = (token(name["first_name"]), token(name["last_name"]))
            if identity not in identities and full_name not in used_names:
                identities.add(identity)
                used_names.add(full_name)
                break
        else:
            raise ValueError("Cannot allocate an unambiguous customer identity")
        street = address["address1"].split(" ", 1)
        if len(street) == 2:
            address["address1"] = f"{rng.randint(1, 9999)} {street[1]}"
        user.update(name=name, address=address)
        user["email"] = varied_email(name, domains[index], formats[index], emails, rng)
        payments = {}
        methods = [
            p
            for p in user["payment_methods"].values()
            if payment_sources is None or p["source"] in payment_sources
        ]
        if not methods:
            methods = [rng.choice(payment_templates)]
        for payment in methods:
            payment = copy.deepcopy(payment)
            payment_id = identifiers.new(payment["source"])
            payment["id"] = payment_id
            if payment["source"] == "credit_card":
                payment["last_four"] = f"{rng.randrange(10000):04d}"
            payments[payment_id] = payment
        if not payments:
            raise ValueError("A source customer has no payment method")
        user["payment_methods"] = payments
        net_gift_spend = Counter()
        for _ in range(count):
            status, size = statuses[position], sizes[position]
            position += 1
            for _ in range(5000):
                items = []
                choices = catalog_choices.copy()
                # Weighted sampling without replacement avoids an unbounded loop
                # when popular variants dominate the source product mix.
                for _ in range(size):
                    selected = rng.choices(
                        range(len(choices)), weights=[v[2] for v in choices], k=1
                    )[0]
                    product_id, variant, _ = choices.pop(selected)
                    items.append(
                        {
                            "name": original["products"][product_id]["name"],
                            "product_id": product_id,
                            "item_id": variant["item_id"],
                            "price": variant["price"],
                            "options": copy.deepcopy(variant["options"]),
                        }
                    )
                order = {
                    "order_id": identifiers.new("order"),
                    "user_id": key,
                    "address": copy.deepcopy(address),
                    "items": items,
                    "fulfillments": [],
                    "status": status,
                    "payment_history": [],
                }
                signature = basket_signature(order)
                if signature not in seen_baskets:
                    seen_baskets.add(signature)
                    break
                manifest["rejected_baskets"] += 1
            else:
                raise ValueError("Cannot generate a novel basket within the retry budget")
            payment_id = rng.choice(list(payments))
            total = sum(cents(item["price"]) for item in items)
            order["payment_history"] = [
                {
                    "transaction_type": "payment",
                    "amount": amount(total),
                    "payment_method_id": payment_id,
                }
            ]
            if status == "cancelled":
                order["cancel_reason"] = rng.choice(["no longer needed", "ordered by mistake"])
                order["payment_history"].append(
                    {
                        "transaction_type": "refund",
                        "amount": amount(total),
                        "payment_method_id": payment_id,
                    }
                )
            else:
                if payments[payment_id]["source"] == "gift_card":
                    net_gift_spend[payment_id] += total
                if status in {"processed", "delivered"}:
                    ids = [item["item_id"] for item in items]
                    split = (
                        rng.randint(1, len(ids) - 1)
                        if len(ids) > 2 and rng.random() < 0.2
                        else len(ids)
                    )
                    for shipment_items in (ids[:split], ids[split:]):
                        if shipment_items:
                            order["fulfillments"].append(
                                {
                                    "tracking_id": [identifiers.new("tracking")],
                                    "item_ids": shipment_items,
                                }
                            )
            expanded["orders"][order["order_id"]] = order
            user["orders"].append(order["order_id"])
        for payment_id, payment in payments.items():
            if payment["source"] == "gift_card":
                spent, peak_spend = 0, 0
                for oid in user["orders"]:
                    for transaction in expanded["orders"][oid]["payment_history"]:
                        if transaction["payment_method_id"] == payment_id:
                            spent += cents(transaction["amount"]) * (
                                1 if transaction["transaction_type"] == "payment" else -1
                            )
                            peak_spend = max(peak_spend, spent)
                opening = max(peak_spend, cents(payment["balance"]) + net_gift_spend[payment_id])
                manifest["opening_gift_balances"][f"{key}/{payment_id}"] = amount(opening)
                payment["balance"] = amount(opening - net_gift_spend[payment_id])
        expanded["users"][key] = user
    if position != len(statuses):
        raise ValueError("Source user-order counts do not match the source order table")
    manifest["validation"] = validate_generated(original, expanded, manifest)
    if manifest["validation"]["errors"]:
        raise ValueError(
            "Generated retail validation failed: " + json.dumps(manifest["validation"]["errors"])
        )
    quality = quality_report(original, expanded)
    failures = []
    if quality["preservation_rate"] != 1:
        failures.append("Original records changed")
    if quality["relationship_violation_totals"]["expanded"]:
        failures.append("Invalid references")
    if (
        quality["tracking"]["expanded"]["identifiers_shared_across_orders"]
        != quality["tracking"]["original"]["identifiers_shared_across_orders"]
    ):
        failures.append("New tracking collisions")
    if quality["novel_basket_rate"] != 1 or quality["duplicate_basket_rate"] != 0:
        failures.append("Baskets are not new and unique")
    if quality["status_total_variation_distance"] > 1e-12:
        failures.append("Status quota mismatch")
    if quality["product_total_variation_distance"] > 0.1:
        failures.append("Product mix shifted by more than 10% TVD")
    identity = quality["customer_diversity"]["generated"]
    if identity["email_domain_count"] < min(len(DOMAINS), len(user_keys)):
        failures.append("Email domain coverage incomplete")
    if identity["email_format_count"] < min(len(FORMATS), len(user_keys)):
        failures.append("Email format coverage incomplete")
    if identity["invalid_emails"] or identity["duplicate_emails"]:
        failures.append("Invalid or repeated generated emails")
    if (
        quality["duplicate_email_values"]["expanded"]
        != quality["duplicate_email_values"]["original"]
    ):
        failures.append("New email collisions with seed records")
    if failures:
        raise ValueError("Retail quality gates failed: " + ", ".join(failures))
    manifest["quality_gates"] = {
        "passed": True,
        "novel_baskets_required": 1.0,
        "duplicate_baskets_allowed": 0,
        "product_mix_max_tvd": 0.1,
        "status_mix_tvd": 0,
        "preserve_all_originals": True,
        "email_domains_required": min(len(DOMAINS), len(user_keys)),
        "email_formats_required": min(len(FORMATS), len(user_keys)),
        "no_new_email_collisions": True,
    }
    return expanded, manifest


def validate_generated(original, expanded, manifest):
    errors = Counter()
    seen_tracking = {
        value
        for order in original["orders"].values()
        for shipment in order.get("fulfillments", [])
        for value in shipment.get("tracking_id", [])
    }
    orders = {k: o for k, o in expanded["orders"].items() if k not in original["orders"]}
    for key, order in orders.items():
        for shipment in order["fulfillments"]:
            for value in shipment["tracking_id"]:
                errors["tracking_reuse"] += value in seen_tracking
                seen_tracking.add(value)
        total = sum(cents(item["price"]) for item in order["items"])
        paid = sum(
            cents(p["amount"])
            for p in order["payment_history"]
            if p["transaction_type"] == "payment"
        )
        refunds = sum(
            cents(p["amount"])
            for p in order["payment_history"]
            if p["transaction_type"] == "refund"
        )
        errors["payment_total"] += paid != total
        errors["refund_total"] += refunds != (total if order["status"] == "cancelled" else 0)
        paid_by_method, refunded_by_method = Counter(), Counter()
        for transaction in order["payment_history"]:
            errors["invalid_transaction"] += (
                transaction["transaction_type"] not in {"payment", "refund"}
                or cents(transaction["amount"]) < 0
            )
            if transaction["transaction_type"] == "payment":
                paid_by_method[transaction["payment_method_id"]] += cents(transaction["amount"])
            elif transaction["transaction_type"] == "refund":
                refunded_by_method[transaction["payment_method_id"]] += cents(transaction["amount"])
        errors["refund_routing"] += (
            order["status"] == "cancelled" and paid_by_method != refunded_by_method
        )
        errors["cancelled_reason"] += order["status"] == "cancelled" and order.get(
            "cancel_reason"
        ) not in {"no longer needed", "ordered by mistake"}
        shipped = [item for shipment in order["fulfillments"] for item in shipment["item_ids"]]
        expected = (
            [item["item_id"] for item in order["items"]]
            if order["status"] in {"processed", "delivered"}
            else []
        )
        errors["shipment_coverage"] += Counter(shipped) != Counter(expected)
        for item in order["items"]:
            variant = expanded["products"][item["product_id"]]["variants"][item["item_id"]]
            errors["catalog_mismatch"] += (
                item["options"] != variant["options"]
                or cents(item["price"]) != cents(variant["price"])
                or not variant["available"]
                or item["name"] != expanded["products"][item["product_id"]]["name"]
            )
    for key, user in expanded["users"].items():
        if key in original["users"]:
            continue
        for payment_id, payment in user["payment_methods"].items():
            if payment["source"] != "gift_card":
                continue
            opening = manifest["opening_gift_balances"].get(f"{key}/{payment_id}")
            net = sum(
                cents(p["amount"]) * (1 if p["transaction_type"] == "payment" else -1)
                for oid in user["orders"]
                for p in orders[oid]["payment_history"]
                if p["payment_method_id"] == payment_id
            )
            errors["gift_card_ledger"] += (
                opening is None
                or cents(opening) - net != cents(payment["balance"])
                or payment["balance"] < 0
            )
            if opening is not None:
                balance = cents(opening)
                for oid in user["orders"]:
                    for transaction in orders[oid]["payment_history"]:
                        if transaction["payment_method_id"] == payment_id:
                            balance -= cents(transaction["amount"]) * (
                                1 if transaction["transaction_type"] == "payment" else -1
                            )
                            errors["gift_card_overdraft"] += balance < 0
    return {
        "generated_orders_checked": len(orders),
        "errors": {key: value for key, value in errors.items() if value},
    }
