"""Exact preservation, relationship, and content-diversity audits for saved retail data."""

import json
from collections import Counter, defaultdict

from .retail_identity import classify_email


def customer_diversity(users):
    """Measure identity and profile coverage within one cohort, excluding record IDs."""
    emails = Counter(u.get("email") for u in users.values())
    classified = [classify_email(u) for u in users.values()]
    domains = Counter(e["domain"] for e in classified if e["domain"] != "invalid")
    formats = Counter(e["format"] for e in classified if e["format"] not in {"invalid", "other"})
    names = {
        (u.get("name", {}).get("first_name"), u.get("name", {}).get("last_name"))
        for u in users.values()
        if u.get("name")
    }
    geography = {
        (u["address"].get("city"), u["address"].get("state"), u["address"].get("zip"))
        for u in users.values()
        if u.get("address")
    }
    return {
        "users": len(users),
        "distinct_full_names": len(names),
        "distinct_first_names": len({n[0] for n in names}),
        "distinct_last_names": len({n[1] for n in names}),
        "geographic_groups": len(geography),
        "email_domains": dict(sorted(domains.items())),
        "email_domain_count": len(domains),
        "email_formats": dict(sorted(formats.items())),
        "email_format_count": len(formats),
        "other_email_formats": sum(e["format"] == "other" for e in classified),
        "invalid_emails": sum(e["format"] == "invalid" for e in classified),
        "numeric_suffixes": sum(e["numeric_suffix"] for e in classified),
        "without_numeric_suffix": sum(not e["numeric_suffix"] for e in classified),
        "duplicate_emails": sum(n - 1 for n in emails.values()),
        "payment_types": dict(
            Counter(
                p.get("source", "unknown")
                for u in users.values()
                for p in u.get("payment_methods", {}).values()
            )
        ),
    }


def diversity_examples(original, expanded, limit=12):
    """Choose inspectable generated records that cover different business and identity values."""
    candidates = []
    for key, user in expanded["users"].items():
        if key in original["users"]:
            continue
        email = classify_email(user)
        for oid in user.get("orders", []):
            order = expanded["orders"][oid]
            features = {
                ("domain", email["domain"]),
                ("format", email["format"]),
                ("suffix", email["numeric_suffix"]),
                ("status", order["status"]),
                ("basket_size", len(order["items"])),
            }
            features.update(("payment", p.get("source")) for p in user["payment_methods"].values())
            candidates.append((key, oid, user, order, email, features))
    examples, covered, selected_users = [], set(), set()
    while candidates and len(examples) < limit:
        candidate = max(
            candidates,
            key=lambda c: (c[0] not in selected_users, len(c[5] - covered)),
        )
        key, oid, user, order, email, features = candidate
        candidates.remove(candidate)
        if key in selected_users:
            continue
        covered.update(features)
        selected_users.add(key)
        examples.append(
            {
                "user_id": key,
                "name": " ".join(user.get("name", {}).values()),
                "email": user.get("email"),
                "email_format": email["format"],
                "city": user.get("address", {}).get("city"),
                "state": user.get("address", {}).get("state"),
                "order_id": oid,
                "status": order["status"],
                "items": [
                    {
                        "name": i.get("name"),
                        "options": i.get("options", {}),
                        "price": i.get("price"),
                    }
                    for i in order["items"]
                ],
                "payment_types": sorted(
                    {p.get("source", "unknown") for p in user["payment_methods"].values()}
                ),
            }
        )
    return examples


def order_signature(order):
    """Business content, excluding identity, customer, address, and payment fields."""
    return json.dumps(
        {"status": order.get("status"), "items": order.get("items", [])}, sort_keys=True
    )


def basket_signature(order):
    """Product and option choices, independent of IDs, prices, status, and item order."""
    return json.dumps(
        sorted(
            json.dumps(
                {
                    "product_id": item.get("product_id"),
                    "options": item.get("options", {}),
                    "quantity": item.get("quantity", 1),
                },
                sort_keys=True,
            )
            for item in order.get("items", [])
        )
    )


def distribution_tvd(left, right):
    if not sum(left.values()) or not sum(right.values()):
        return None
    return (
        sum(
            abs(left[k] / sum(left.values()) - right[k] / sum(right.values()))
            for k in left.keys() | right.keys()
        )
        / 2
    )


def relationship_checks(data):
    errors = Counter()
    users, orders, products = (data.get(k, {}) for k in ("users", "orders", "products"))
    for key, order in orders.items():
        user = users.get(order.get("user_id"))
        if user is None:
            errors["missing_order_owner"] += 1
        elif key not in user.get("orders", []):
            errors["missing_order_backlink"] += 1
        if order.get("order_id") != key:
            errors["order_key_mismatch"] += 1
        item_ids = {item.get("item_id") for item in order.get("items", [])}
        for item in order.get("items", []):
            product = products.get(item.get("product_id"))
            if product is None:
                errors["missing_product"] += 1
            elif item.get("item_id") not in product.get("variants", {}):
                errors["missing_item_variant"] += 1
        if user:
            for payment in order.get("payment_history", []):
                if payment.get("payment_method_id") not in user.get("payment_methods", {}):
                    errors["missing_payment_method"] += 1
        for shipment in order.get("fulfillments", []):
            errors["invalid_shipment_items"] += sum(
                item not in item_ids for item in shipment.get("item_ids", [])
            )
    for user_id, user in users.items():
        for key in user.get("orders", []):
            if key not in orders:
                errors["missing_user_order"] += 1
            elif orders[key].get("user_id") != user_id:
                errors["wrong_order_owner"] += 1
    return {key: value for key, value in errors.items() if value}


def quality_report(original, expanded):
    preservation = {}
    for table, rows in original.items():
        preserved = sum(expanded.get(table, {}).get(key) == value for key, value in rows.items())
        missing = sum(key not in expanded.get(table, {}) for key in rows)
        preservation[table] = {
            "original": len(rows),
            "preserved": preserved,
            "missing": missing,
            "modified": len(rows) - preserved - missing,
            "added": sum(key not in rows for key in expanded.get(table, {})),
        }
    added_orders = {
        key: order for key, order in expanded["orders"].items() if key not in original["orders"]
    }
    original_signatures = {order_signature(order) for order in original["orders"].values()}
    signature_counts = Counter(order_signature(order) for order in added_orders.values())
    new_signatures = set(signature_counts) - original_signatures
    original_baskets = {basket_signature(o) for o in original["orders"].values()}
    baskets = Counter(basket_signature(o) for o in added_orders.values())
    novel_baskets = set(baskets) - original_baskets
    products = {
        "original": Counter(
            i["product_id"] for o in original["orders"].values() for i in o["items"]
        ),
        "generated": Counter(i["product_id"] for o in added_orders.values() for i in o["items"]),
    }
    basket_sizes = {
        "original": Counter(len(o["items"]) for o in original["orders"].values()),
        "generated": Counter(len(o["items"]) for o in added_orders.values()),
    }
    order_counts = {
        "original": Counter(len(u["orders"]) for u in original["users"].values()),
        "generated": Counter(
            len(u["orders"]) for k, u in expanded["users"].items() if k not in original["users"]
        ),
    }
    original_status = Counter(order["status"] for order in original["orders"].values())
    added_status = Counter(order["status"] for order in added_orders.values())
    count = len(added_orders)
    status_tvd = None
    if count and original["orders"]:
        status_tvd = (
            sum(
                abs(original_status[k] / len(original["orders"]) - added_status[k] / count)
                for k in original_status.keys() | added_status.keys()
            )
            / 2
        )
    tracking = {}
    for label, rows in (("original", original["orders"]), ("expanded", expanded["orders"])):
        ids = defaultdict(set)
        for key, order in rows.items():
            for shipment in order.get("fulfillments", []):
                for value in shipment.get("tracking_id", []):
                    ids[value].add(key)
        tracking[label] = {
            "identifiers": len(ids),
            "identifiers_shared_across_orders": sum(len(keys) > 1 for keys in ids.values()),
            "orders_with_shared_tracking": len(
                set().union(*(keys for keys in ids.values() if len(keys) > 1))
            )
            if any(len(keys) > 1 for keys in ids.values())
            else 0,
        }
    original_emails = Counter(user.get("email") for user in original["users"].values())
    expanded_emails = Counter(user.get("email") for user in expanded["users"].values())
    checks = {
        label: relationship_checks(data)
        for label, data in (("original", original), ("expanded", expanded))
    }
    preserved = sum(row["preserved"] for row in preservation.values())
    original_count = sum(map(len, original.values()))
    return {
        "preservation": preservation,
        "original_records": original_count,
        "preserved_records": preserved,
        "preservation_rate": preserved / original_count if original_count else None,
        "relationship_violations": checks,
        "relationship_violation_totals": {k: sum(v.values()) for k, v in checks.items()},
        "duplicate_email_values": {
            "original": sum(n > 1 for n in original_emails.values()),
            "expanded": sum(n > 1 for n in expanded_emails.values()),
        },
        "customer_diversity": {
            "original": customer_diversity(original["users"]),
            "generated": customer_diversity(
                {k: u for k, u in expanded["users"].items() if k not in original["users"]}
            ),
        },
        "diversity_examples": diversity_examples(original, expanded),
        "diversity_scope": "Customer values and email formats measured separately from basket novelty. Examples are selected for coverage, not randomly sampled. Domains and formats have balanced generator quotas, not estimated population frequencies. Names, geographic groups, and product types come from the seed; new combinations are not new categories.",
        "generated_orders": count,
        "distinct_generated_order_signatures": len(signature_counts),
        "novel_generated_order_signatures": len(new_signatures),
        "orders_with_novel_content": sum(signature_counts[s] for s in new_signatures),
        "novel_order_rate": sum(signature_counts[s] for s in new_signatures) / count
        if count
        else None,
        "duplicate_content_rate": 1 - len(signature_counts) / count if count else None,
        "most_repeated_signature_count": max(signature_counts.values(), default=0),
        "distinct_generated_baskets": len(baskets),
        "orders_with_novel_baskets": sum(baskets[s] for s in novel_baskets),
        "novel_basket_rate": sum(baskets[s] for s in novel_baskets) / count if count else None,
        "duplicate_basket_rate": 1 - len(baskets) / count if count else None,
        "product_distribution": {k: dict(v) for k, v in products.items()},
        "product_total_variation_distance": distribution_tvd(
            products["original"], products["generated"]
        ),
        "basket_size_distribution": {k: dict(v) for k, v in basket_sizes.items()},
        "basket_size_total_variation_distance": distribution_tvd(
            basket_sizes["original"], basket_sizes["generated"]
        ),
        "orders_per_user_distribution": {k: dict(v) for k, v in order_counts.items()},
        "orders_per_user_total_variation_distance": distribution_tvd(
            order_counts["original"], order_counts["generated"]
        ),
        "status_distribution": {"original": dict(original_status), "generated": dict(added_status)},
        "status_total_variation_distance": status_tvd,
        "tracking": tracking,
        "signature_definition": "Exact JSON of status and ordered items, including product, variant options, quantity fields if present, and price. Order ID, customer ID, address, payment history, and fulfillment tracking are excluded.",
        "basket_signature_definition": "Sorted product-and-option choices, including quantity when present; ignores order/customer/variant IDs, prices, status, address, payment, tracking, and item sequence. New baskets are new combinations within the existing catalog, not new product types.",
        "assessment": "Preservation, references, business-choice novelty, distribution shift, and tracking reuse are separate measures. New IDs or price changes do not establish a new basket. Catalog recombination does not establish new product types or broad semantic realism.",
    }
