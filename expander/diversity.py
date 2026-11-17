"""Observable diversity metrics; unique identifiers alone do not establish useful variety."""

import json
import unicodedata
from collections import Counter


def normalized(value):
    if isinstance(value, str):
        return " ".join(unicodedata.normalize("NFKC", value).casefold().split())
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        return "number:" + json.dumps(value)
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def distribution(values, original=()):
    counts = Counter(normalized(value) for value in values)
    baseline = {normalized(value) for value in original}
    total = sum(counts.values())
    return {
        "count": total,
        "distinct": len(counts),
        "distinct_fraction": len(counts) / total if total else None,
        "novel_fraction": (
            sum(count for value, count in counts.items() if value not in baseline) / total
            if total
            else None
        ),
        "largest_share": max(counts.values()) / total if total else None,
    }


def environment_diversity(original, additions, domain):
    """Measure the actual accepted cohort, including business choices and geography."""
    users = list(additions["users"].values())
    source_users = list(original["users"].values())
    result = {}
    for field in ("first_name", "last_name"):
        result[field] = distribution(
            [u.get("name", {}).get(field) for u in users],
            [u.get("name", {}).get(field) for u in source_users],
        )
    for field in ("city", "state", "zip"):
        result[field] = distribution(
            [u.get("address", {}).get(field) for u in users],
            [u.get("address", {}).get(field) for u in source_users],
        )
    if domain == "retail":
        items = [item for order in additions["orders"].values() for item in order["items"]]
        available = {
            iid
            for product in original["products"].values()
            for iid, variant in product["variants"].items()
            if variant.get("available", True)
        }
        result["products"] = distribution([i["product_id"] for i in items])
        result["variants"] = distribution([i["item_id"] for i in items])
        result["available_variant_coverage"] = (
            len({i["item_id"] for i in items} & available) / len(available) if available else None
        )
        result["basket_sizes"] = distribution(
            [len(o["items"]) for o in additions["orders"].values()]
        )
    else:
        rows = list(additions["reservations"].values())
        for field in ("cabin", "insurance", "flight_type"):
            result[field] = distribution([r[field] for r in rows])
        result["routes"] = distribution([(r["origin"], r["destination"]) for r in rows])
        result["passenger_counts"] = distribution([len(r["passengers"]) for r in rows])
    return result
