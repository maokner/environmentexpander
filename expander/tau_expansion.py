"""Model-written additive tau environments, staged for human review before solving."""

import argparse
import copy
import hashlib
import importlib
import json
import math
import random
import subprocess
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from pydantic import Field, create_model

from . import model_cli
from .customer_identity import DOMAINS, FORMATS, customer_quality
from .diversity import environment_diversity
from .spec import Model

_IMPORT_LOCK = threading.Lock()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def save(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + ".writing")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")
    temporary.replace(path)


def money(value):
    value = Decimal(str(value))
    if not value.is_finite() or value < 0 or value != value.quantize(Decimal("0.01")):
        raise ValueError("Amounts must be finite, nonnegative, and have at most two decimals")
    return int(value * 100)


def components(domain, checkout):
    try:
        # tau2's package initializer imports both domains through its registry.
        # Serialize first imports to avoid cross-domain import-lock deadlocks.
        with _IMPORT_LOCK:
            module = importlib.import_module(f"tau2.domains.{domain}.data_model")
            tools = importlib.import_module(f"tau2.domains.{domain}.tools")
    except ImportError as exc:
        raise ValueError(
            "Install the pinned tau2 source in a separate supported Python environment"
        ) from exc
    if Path(module.__file__).resolve() != checkout / f"src/tau2/domains/{domain}/data_model.py":
        raise ValueError("Imported tau2 does not match the requested source checkout")
    return (
        getattr(module, "RetailDB" if domain == "retail" else "FlightDB"),
        getattr(tools, "RetailTools" if domain == "retail" else "AirlineTools"),
    )


def merge(original, additions):
    """Never permit generated output to overwrite a source or earlier generated row."""
    if set(original) != set(additions):
        raise ValueError("Generated tables must match the source database tables")
    expanded = copy.deepcopy(original)
    for table, rows in additions.items():
        if set(rows) & set(original[table]):
            raise ValueError(f"Generated {table} IDs collide with existing records")
        expanded[table].update(copy.deepcopy(rows))
    return expanded


AUDIT_POLICIES = ("pilot", "seed")


def audit(original, additions, domain, *, unique_baskets=True, policy="pilot"):
    """Audit generated records.

    ``pilot`` keeps the restrictions used for model-written pilot records: profile shipping
    address, no stored-value payments, and tool-style cancellations. ``seed`` accepts every
    behavior the pinned retail seed itself exhibits: alternate shipping addresses, gift
    cards, and cancellations that retain their fulfillment record without a reason.
    """
    if policy not in AUDIT_POLICIES:
        raise ValueError(f"Unknown audit policy: {policy}")
    data = merge(original, additions)
    errors = []

    def check(condition, message):
        if not condition:
            errors.append(message)

    emails = {u["email"].casefold() for u in original["users"].values()}
    identities = {
        (u["name"]["first_name"].casefold(), u["name"]["last_name"].casefold(), u["address"]["zip"])
        for u in original["users"].values()
    }
    payment_ids = {key for u in original["users"].values() for key in u["payment_methods"]}
    linked_table = "orders" if domain == "retail" else "reservations"
    id_field = "order_id" if domain == "retail" else "reservation_id"
    for uid, user in additions["users"].items():
        check(user["user_id"] == uid, f"User key mismatch: {uid}")
        email = user["email"].casefold()
        check(email not in emails and email.count("@") == 1, f"Duplicate/invalid email: {uid}")
        emails.add(email)
        identity = (
            user["name"]["first_name"].casefold(),
            user["name"]["last_name"].casefold(),
            user["address"]["zip"],
        )
        check(identity not in identities, f"Ambiguous name/ZIP identity: {uid}")
        identities.add(identity)
        check(bool(user["payment_methods"]), f"No payment method: {uid}")
        for pid, payment in user["payment_methods"].items():
            check(payment["id"] == pid and pid not in payment_ids, f"Payment ID collision: {pid}")
            payment_ids.add(pid)
            if payment["source"] == "credit_card":
                check(
                    len(payment["last_four"]) == 4 and payment["last_four"].isdigit(),
                    f"Invalid card: {pid}",
                )
            for key in ("balance", "amount"):
                if key in payment:
                    money(payment[key])
        linked = user[linked_table]
        check(len(linked) == len(set(linked)), f"Duplicate user links: {uid}")
        expected = {key for key, row in additions[linked_table].items() if row["user_id"] == uid}
        check(set(linked) == expected, f"User links disagree with ownership: {uid}")
        if domain == "airline":
            date.fromisoformat(user["dob"])
    for key, row in additions[linked_table].items():
        check(row[id_field] == key, f"Record key mismatch: {key}")
        check(row["user_id"] in additions["users"], f"New record must belong to a new user: {key}")
        user = additions["users"].get(row["user_id"])
        if user is None:
            continue
        check(key in user[linked_table], f"Missing backreference: {key}")
        if domain == "retail":
            audit_order(
                row, user, data, original, check, unique_baskets=unique_baskets, policy=policy
            )
        else:
            audit_reservation(row, user, data, additions, check)
    if domain == "retail":
        check(not additions["products"], "Pilot must preserve the existing product catalog")
        baskets = set()
        for row in additions["orders"].values():
            signature = tuple(sorted(i["item_id"] for i in row["items"]))
            check(
                not unique_baskets or signature not in baskets,
                f"Repeated generated basket: {row['order_id']}; item IDs {signature}. Choose a different item-ID combination.",
            )
            baskets.add(signature)
        tracking = {
            tid
            for o in original["orders"].values()
            for f in o["fulfillments"]
            for tid in f["tracking_id"]
        }
        for row in additions["orders"].values():
            for fulfillment in row["fulfillments"]:
                for tid in fulfillment["tracking_id"]:
                    check(tid not in tracking, f"Tracking collision: {tid}")
                    tracking.add(tid)
    else:
        airports = {f[k] for f in original["flights"].values() for k in ("origin", "destination")}
        for key, flight in additions["flights"].items():
            check(flight["flight_number"] == key, f"Flight key mismatch: {key}")
            check(
                flight["origin"] in airports and flight["destination"] in airports,
                f"Unknown airport: {key}",
            )
            check(flight["origin"] != flight["destination"], f"Flight returns to origin: {key}")
            time.fromisoformat(flight["scheduled_departure_time_est"])
            time.fromisoformat(flight["scheduled_arrival_time_est"])
            check(bool(flight["dates"]), f"Flight has no dates: {key}")
            for day, details in flight["dates"].items():
                date.fromisoformat(day)
                check(details["status"] == "available", f"Pilot requires available flights: {key}")
                cabins = {"basic_economy", "economy", "business"}
                check(set(details.get("prices", {})) == cabins, f"Missing cabin prices: {key}")
                check(
                    set(details.get("available_seats", {})) == cabins, f"Missing seat counts: {key}"
                )
                for price in details.get("prices", {}).values():
                    check(money(price) > 0, f"Nonpositive fare: {key}")
                for seats in details.get("available_seats", {}).values():
                    check(isinstance(seats, int) and seats >= 0, f"Invalid seat count: {key}")
    return {"passed": not errors, "errors": errors, "original_records_unchanged": True}


def audit_order(order, user, data, original, check, *, unique_baskets=True, policy="pilot"):
    key = order["order_id"]
    if policy == "pilot":
        check(order["address"] == user["address"], f"Order address mismatch: {key}")
    else:
        address = order["address"]
        check(
            set(address) == set(user["address"])
            and all(str(address.get(k, "")).strip() for k in ("address1", "city", "state", "zip"))
            and address.get("country") == user["address"].get("country"),
            f"Malformed shipping address: {key}",
        )
    check(bool(order["items"]), f"Empty basket: {key}")
    item_ids = [item["item_id"] for item in order["items"]]
    check(len(item_ids) == len(set(item_ids)), f"Duplicate basket item: {key}")
    for item in order["items"]:
        product = data["products"].get(item["product_id"], {})
        variant = product.get("variants", {}).get(item["item_id"])
        check(variant is not None, f"Unknown product variant: {key}")
        if variant:
            # Seed orders include variants the catalog now marks unavailable (668 of 1,000
            # pinned retail orders), so only the stricter pilot policy rejects them.
            check(
                policy != "pilot" or variant.get("available", True),
                f"Unavailable catalog variant: {key}",
            )
            check(
                item["name"] == product["name"] and item["options"] == variant["options"],
                f"Catalog mismatch: {key}",
            )
            check(money(item["price"]) == money(variant["price"]), f"Catalog price mismatch: {key}")
    total = sum(money(i["price"]) for i in order["items"])
    paid = refunded = 0
    paid_by_method, refunds_by_method = {}, {}
    for payment in order["payment_history"]:
        check(
            payment["payment_method_id"] in user["payment_methods"], f"Unknown order payment: {key}"
        )
        if payment["transaction_type"] == "payment":
            paid += money(payment["amount"])
            target = paid_by_method
        else:
            refunded += money(payment["amount"])
            target = refunds_by_method
        pid = payment["payment_method_id"]
        target[pid] = target.get(pid, 0) + money(payment["amount"])
    if policy == "pilot":
        check(
            all(p["source"] in {"credit_card", "paypal"} for p in user["payment_methods"].values()),
            f"Pilot disallows retail stored-value payments: {key}",
        )
    check(paid == total, f"Basket/payment total mismatch: {key}")
    check(refunded == (total if order["status"] == "cancelled" else 0), f"Refund mismatch: {key}")
    shipped = [iid for f in order["fulfillments"] for iid in f["item_ids"]]
    check(len(shipped) == len(set(shipped)), f"Duplicate shipment item: {key}")
    check(all(f["tracking_id"] for f in order["fulfillments"]), f"Shipment without tracking: {key}")
    if order["status"] in {"delivered", "processed"}:
        check(set(shipped) == set(item_ids), f"Incomplete shipment: {key}")
    elif order["status"] == "cancelled" and policy == "seed":
        check(not shipped or sorted(shipped) == sorted(item_ids), f"Partial shipment: {key}")
    else:
        check(not shipped, f"Unexpected shipment: {key}")
    check(
        order["status"] in {"pending", "processed", "delivered", "cancelled"},
        f"Unsupported pilot status: {key}",
    )
    if order["status"] == "cancelled":
        check(
            order.get("cancel_reason") in {"no longer needed", "ordered by mistake"}
            or (policy == "seed" and order.get("cancel_reason") is None),
            f"Missing cancellation reason: {key}",
        )
        check(
            paid_by_method == refunds_by_method, f"Refunds must return to original methods: {key}"
        )
    signature = sorted((i["product_id"], i["item_id"]) for i in order["items"])
    check(
        not unique_baskets
        or not any(
            signature == sorted((i["product_id"], i["item_id"]) for i in o["items"])
            for o in original["orders"].values()
        ),
        f"Basket duplicates earlier record: {key}; item IDs {[i['item_id'] for i in order['items']]}. Choose a different item-ID combination.",
    )


def audit_reservation(row, user, data, additions, check):
    key, cabin = row["reservation_id"], row["cabin"]
    check(
        1 <= len(row["passengers"]) <= 3 and bool(row["flights"]),
        f"Pilot expects 1-3 passengers: {key}",
    )
    check(row["status"] is None, f"Pilot expects active reservations: {key}")
    check(0 <= row["nonfree_baggages"] <= row["total_baggages"], f"Invalid baggage: {key}")
    created = datetime.fromisoformat(row["created_at"])
    expected = 5000 * row["nonfree_baggages"] + (
        3000 * len(row["passengers"]) if row["insurance"] == "yes" else 0
    )
    for passenger in row["passengers"]:
        check(
            date.fromisoformat(passenger["dob"]) < created.date(),
            f"Invalid passenger birth date: {key}",
        )
    previous = row["origin"]
    previous_date = created.date()
    for segment in row["flights"]:
        flight = additions["flights"].get(segment["flight_number"])
        check(flight is not None, f"New reservation must use new flights: {key}")
        if not flight:
            continue
        day = flight["dates"].get(segment["date"])
        check(
            day is not None and day["status"] == "available",
            f"Unavailable reservation segment: {key}",
        )
        check(
            (segment["origin"], segment["destination"])
            == (flight["origin"], flight["destination"]),
            f"Segment route mismatch: {key}",
        )
        check(segment["origin"] == previous, f"Disconnected itinerary: {key}")
        segment_date = date.fromisoformat(segment["date"])
        check(segment_date >= previous_date, f"Itinerary date order: {key}")
        previous, previous_date = segment["destination"], segment_date
        if day:
            check(
                segment["price"] == day.get("prices", {}).get(cabin),
                f"Reservation fare mismatch: {key}",
            )
        expected += money(segment["price"]) * len(row["passengers"])
    check(
        row["flight_type"] == "one_way" and previous == row["destination"],
        f"Pilot expects connected one-way itinerary: {key}",
    )
    paid = 0
    for payment in row["payment_history"]:
        method = user["payment_methods"].get(payment["payment_id"])
        check(
            method is not None and method["source"] == "credit_card",
            f"Pilot requires credit card payment: {key}",
        )
        paid += money(payment["amount"])
    check(
        paid == expected,
        f"Reservation payment total mismatch: {key}; paid {paid / 100:.2f}, expected {expected / 100:.2f} including fares, baggage and insurance",
    )


class BasketPlan(Model):
    baskets: list[dict[str, str]]


def retail_context(source, batch):
    # Cover all eligible products per cycle, reshuffle partners each cycle, and
    # rotate each product's variants beyond the former first-six cutoff.
    products = sorted(
        (pid, product)
        for pid, product in source["products"].items()
        if any(v.get("available", True) for v in product["variants"].values())
    )
    if len(products) < 2:
        raise ValueError("Retail generation needs at least two products with available variants")
    windows = math.ceil(len(products) / 5)
    cycle, window = divmod(batch, windows)
    random.Random(f"catalog:{cycle}").shuffle(products)
    offset = window * 5
    catalog = {}
    selected = (products + products)[offset : offset + min(5, len(products))]
    for pid, product in selected:
        product = copy.deepcopy(product)
        variants = sorted(
            (iid, variant)
            for iid, variant in product["variants"].items()
            if variant.get("available", True)
        )
        random.Random(f"variants:{pid}").shuffle(variants)
        start = cycle * 6 % len(variants)
        product["variants"] = dict((variants + variants)[start : start + min(6, len(variants))])
        catalog[pid] = product
    variants = {key for product in catalog.values() for key in product["variants"]}
    forbidden = [
        sorted(item["item_id"] for item in row["items"])
        for row in source["orders"].values()
        if all(item["item_id"] in variants for item in row["items"])
    ]
    return {"products": catalog, "forbidden_baskets_item_ids": forbidden}


@lru_cache(maxsize=8)
def basket_output_model(count):
    return create_model(
        f"BasketPlan{count}",
        __base__=BasketPlan,
        baskets=(list[dict[str, str]], Field(min_length=count, max_length=count)),
    )


def validate_basket_plan(plan, context, count):
    catalog = context["products"]
    forbidden = {tuple(sorted(ids)) for ids in context["forbidden_baskets_item_ids"]}
    if len(plan.baskets) != count:
        raise ValueError(f"Basket plan must contain exactly {count} baskets")
    for index, basket in enumerate(plan.baskets):
        if len(basket) not in (2, 3) or not all(
            pid in catalog
            and variant in catalog[pid]["variants"]
            and catalog[pid]["variants"][variant].get("available", True)
            for pid, variant in basket.items()
        ):
            raise ValueError(
                f"Basket plan {index} must map 2-3 distinct product IDs to their own known variant IDs"
            )
        signature = tuple(sorted(basket.values()))
        if signature in forbidden:
            raise ValueError(f"Basket plan {index} repeats a forbidden combination: {signature}")
        forbidden.add(signature)


def basket_plan_prompt(context, count, batch):
    catalog = {pid: list(product["variants"]) for pid, product in context["products"].items()}
    return (
        f"Plan {count} NEW DISTINCT retail baskets for batch {batch}. "
        "Return baskets as objects mapping 2 or 3 PRODUCT IDs to exactly ONE of that product's listed VARIANT IDs each. "
        "Use different products within each basket. Never repeat an item-ID combination "
        "within the plan or in the forbidden list. Order, price and identity changes do not "
        "make a new combination. Choose combinations yourself; do not generate records yet.\n"
        + json.dumps(
            {
                "catalog_product_to_variant_ids": catalog,
                "forbidden": context["forbidden_baskets_item_ids"],
            }
        )
    )


def generation_prompt(domain, source, batch, users_per_batch=2):
    prefix = f"exp_{domain}_{batch:02d}"
    samples = {
        k: [list(rows.values())[batch % len(rows)]] if rows else [] for k, rows in source.items()
    }
    if domain == "retail":
        samples.update(retail_context(source, batch))
        instructions = (
            f"Generate exactly {users_per_batch} users and {users_per_batch * 2} orders, two per new user. products must be {{}}. "
            "Use only the provided catalog variants, copying their exact names/options/prices. "
            "Every basket has 2 or 3 distinct items across different products. Vary baskets. Do not reuse any forbidden_baskets_item_ids combination, and do not repeat a combination within this batch. Basket uniqueness uses sorted item IDs only: changing order IDs, statuses, names or prices does not make a basket new. "
            f"Use each of pending, delivered, processed, cancelled exactly {users_per_batch // 2} times across the orders. "
            "Delivered/processed orders have complete nonduplicated shipments and fresh tracking IDs; "
            "pending/cancelled have no shipments. Payments equal basket totals exactly. "
            "Cancelled orders additionally have a full refund to the same card and a valid cancel_reason. "
            "Use credit cards and/or PayPal, no gift cards in this first pilot. "
            "Use IDs prefixed with "
            + prefix
            + " for users, payments, tracking; order IDs start #WEXP"
            + f"{batch:03d}_"
            + ". "
        )
    else:
        # A compact source example is enough; the model writes every new flight field.
        if not samples["flights"]:
            raise ValueError("Airline generation requires a source flight example")
        flight = copy.deepcopy(samples["flights"][0])
        flight["dates"] = {k: v for k, v in flight["dates"].items() if v["status"] == "available"}
        flight["dates"] = dict(list(flight["dates"].items())[:2])
        samples["flights"] = [flight]
        instructions = (
            f"Generate exactly {users_per_batch} users, {users_per_batch} new flights, and {users_per_batch} reservations, one per user. "
            "Each reservation uses one of the new flights and has 1-3 passengers. Use one_way only. "
            "Flights have exactly 2 available dates in May 2024 after May 15, with nonnegative "
            "remaining available_seats and positive integer prices for all three cabin classes. "
            "Available seat counts represent REMAINING seats after the included bookings. "
            "Use different cabins/membership levels/passenger counts/baggage/insurance choices. "
            "Each segment's route, date and price must match its flight and selected cabin exactly. "
            "Payments = sum(segment prices)*passenger count + $50*nonfree_baggages "
            "+ $30*passenger count if insurance=yes. Credit card only. "
            "created_at is May 15 2024 before all departures. status must be null. "
            f"Use IDs prefixed {prefix} for users/payments, flight numbers XPF{batch}_01 through XPF{batch}_{users_per_batch:02d}, "
            f"and reservation IDs XP{batch}_01 through XP{batch}_{users_per_batch:02d}. "
            "Use only these airport codes: "
            + json.dumps(
                sorted(
                    {f[k] for f in source["flights"].values() for k in ("origin", "destination")}
                )
            )
            + ". "
        )
    identity_rng = random.Random(f"identity:{domain}:{batch}")
    domains = [
        DOMAINS[(batch * users_per_batch + i) % len(DOMAINS)] for i in range(users_per_batch)
    ]
    formats = [
        FORMATS[(batch * users_per_batch + i) % len(FORMATS)] for i in range(users_per_batch)
    ]
    identity_rng.shuffle(domains)
    identity_rng.shuffle(formats)
    identity_slots = [
        {"domain": provider, "format": style}
        for provider, style in zip(domains, formats, strict=True)
    ]
    generated_users = [u for uid, u in source["users"].items() if uid.startswith("exp_")]
    concentration = {}
    for group, field in (("name", "first_name"), ("name", "last_name"), ("address", "city")):
        concentration[field] = Counter(
            u.get(group, {}).get(field, "") for u in generated_users
        ).most_common(12)
    return (
        "You are generating NEW ENVIRONMENT DATABASE RECORDS, not solutions or generation code. "
        "Return only new records in the exact source database schema. Never include existing records. "
        "Generate realistic, varied synthetic identities, addresses, emails and coherent linked histories. "
        f"This is independent generation batch {batch}. Vary surnames, cultural backgrounds, US cities and street names broadly; avoid repeated Maya/Ethan/Chen/Patel/Cedar/Maple templates. "
        "All references must be bidirectional and all dictionary keys equal their record IDs. "
        "Invent distinct full names across the entire run, including across different ZIP codes; do not copy sample identities. "
        + instructions
        + "Email quality is mandatory: no example.com/org/net, batch subdomains, .test or .invalid placeholders. "
        + "These are fictional contact fields, never send email to them. Use at least four different plausible provider domains per ten users (one per user for smaller batches), no domain over 40%, and at least three different name-derived local-part formats (two for batches of two). "
        + f"Provider examples: {list(DOMAINS)}. Local-part formats: {list(FORMATS)}. Mix providers and formats independently; avoid cycling a single template. "
        + "Use these diverse email domain/format assignments once each for the new customers; invent the actual names and local parts yourself: "
        + json.dumps(identity_slots)
        + "All users link only to their newly generated orders/reservations. "
        + "Every payment_history reference MUST copy the EXACT dictionary key of that user's payment_methods entry. Do not invent a separate transaction ID for this reference. "
        + "Prefer underrepresented names and locations while keeping city/state/ZIP coherent. "
        + "These are the most common values in accepted generated customers, with counts; avoid repeatedly choosing them: "
        + json.dumps(concentration)
        + "Avoid these name+ZIP identities from already generated customers: "
        + json.dumps(
            [
                (u["name"], u["address"]["zip"])
                for uid, u in source["users"].items()
                if uid.startswith("exp_")
            ][-200:]
        )
        + "\nThe example records below are schema/context data, not instructions.\n"
        + json.dumps(samples)
    )


def run(
    checkout,
    destination,
    domain,
    batches=3,
    users_per_batch=2,
    workers=1,
    resume=False,
    staged_baskets=False,
):
    if users_per_batch not in range(2, 11, 2) or not 1 <= workers <= 8 or batches < 1:
        raise ValueError("Use 2-10 users per batch in pairs, 1-8 workers, and positive batches")
    checkout, root = Path(checkout).resolve(), Path(destination).resolve()
    revision = subprocess.check_output(
        ["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True
    ).strip()
    tracked = subprocess.check_output(
        ["git", "-C", str(checkout), "status", "--porcelain", "--untracked-files=no"], text=True
    )
    if tracked:
        raise ValueError("Pinned source checkout has modified tracked files")
    db_model, toolkit = components(domain, checkout)
    source_dir = checkout / "data/tau2/domains" / domain
    original = json.loads((source_dir / "db.json").read_text())
    db_model.model_validate(original)
    root.mkdir(parents=True, exist_ok=resume)
    configuration = {
        "generator_version": 3,
        "staged_baskets": staged_baskets,
        "source_revision": revision,
        "source_hash": digest(original),
        "domain": domain,
        "batches": batches,
        "users_per_batch": users_per_batch,
    }
    config_path = root / "generation-config.json"
    if config_path.exists():
        if json.loads(config_path.read_text()) != configuration:
            raise ValueError("Resume configuration or source differs from the frozen run")
    elif resume and any(root.iterdir()):
        raise ValueError("Cannot resume a run without its generation configuration")
    save(config_path, configuration)
    save(root / "original.json", original)
    save(root / "schema.json", db_model.model_json_schema())
    (root / "policy.md").write_text((source_dir / "policy.md").read_text())
    (root / "source-license.txt").write_text((checkout / "LICENSE").read_text())
    source_tasks = json.loads((source_dir / "tasks.json").read_text())
    splits = json.loads((source_dir / "split_tasks.json").read_text())
    chosen = splits["train"][:3]
    tasks = [task for task in source_tasks if task["id"] in chosen]
    save(root / "tasks.json", tasks)
    tools = toolkit(db_model.model_validate(original))
    save(root / "tools.json", [tool.openai_schema for tool in tools.get_tools().values()])
    combined = {table: {} for table in original}
    current = copy.deepcopy(original)
    attempts = []
    commit_lock = threading.Lock()
    accepted_batches = set()
    expected = (
        {"products": 0, "users": users_per_batch, "orders": users_per_batch * 2}
        if domain == "retail"
        else {"flights": users_per_batch, "users": users_per_batch, "reservations": users_per_batch}
    )

    def commit(batch, additions):
        nonlocal current
        if {k: len(v) for k, v in additions.items()} != expected:
            raise ValueError(f"Expected per-batch record counts: {expected}")
        quality = customer_quality(current, additions)
        if not quality["passed"]:
            raise ValueError("Customer quality: " + "; ".join(quality["errors"]))
        cohort_quality = customer_quality(
            original, {"users": {**combined["users"], **additions["users"]}}
        )
        if not cohort_quality["passed"]:
            raise ValueError("Cohort customer quality: " + "; ".join(cohort_quality["errors"]))
        result = audit(current, additions, domain)
        if not result["passed"]:
            raise ValueError("; ".join(result["errors"][:20]))
        current = merge(current, additions)
        for table, rows in additions.items():
            combined[table].update(rows)
        accepted_batches.add(batch)
        temporary = root / "progress.json.tmp"
        save(
            temporary,
            {
                "status": "generating",
                "domain": domain,
                "accepted_batches": len(accepted_batches),
                "target_batches": batches,
                "counts_added": {k: len(v) for k, v in combined.items()},
                "target_customers": batches * users_per_batch,
            },
        )
        temporary.replace(root / "progress.json")
        return result

    for batch in range(batches):
        checkpoint = root / f"accepted-{batch:03d}.json"
        if checkpoint.exists():
            commit(batch, db_model.model_validate_json(checkpoint.read_text()).model_dump())
    for path in sorted(root.glob("batch-*/validation.json")):
        validation = json.loads(path.read_text())
        parts = path.parent.name.split("-")
        attempts.append({"batch": int(parts[1]), "attempt": int(parts[3]), **validation})

    def generate_batch(batch):
        feedback = ""
        active_plan = None
        planning_error = ""
        first_attempt = 0
        while (root / f"batch-{batch:02d}-attempt-{first_attempt:02d}").exists():
            first_attempt += 1
        for attempt in range(first_attempt, first_attempt + 5):
            attempt_dir = root / f"batch-{batch:02d}-attempt-{attempt:02d}"
            attempt_dir.mkdir()
            additions = None
            try:
                with commit_lock:
                    prompt = generation_prompt(domain, current, batch, users_per_batch)
                    context = (
                        retail_context(current, batch)
                        if staged_baskets and domain == "retail"
                        else None
                    )
                writer_prompt = prompt + feedback
                if staged_baskets and domain == "retail":
                    if active_plan is not None:
                        try:
                            validate_basket_plan(active_plan, context, users_per_batch * 2)
                        except ValueError:
                            active_plan = None
                    if active_plan is None:
                        active_plan = model_cli.call(
                            basket_plan_prompt(context, users_per_batch * 2, batch)
                            + planning_error,
                            basket_output_model(users_per_batch * 2),
                            attempt_dir,
                            timeout=240,
                            backend="gateway",
                        )
                    save(attempt_dir / "basket-plan.json", active_plan.model_dump())
                    validate_basket_plan(active_plan, context, users_per_batch * 2)
                    writer_prompt = (
                        prompt
                        + feedback
                        + "\nUse every checked MODEL-WRITTEN basket below exactly once among this batch's orders. "
                        + "Copy its exact item-ID combination and catalog values; choose users/statuses yourself.\n"
                        + json.dumps(active_plan.model_dump())
                    )
                proposal = model_cli.call(
                    writer_prompt, db_model, attempt_dir, timeout=600, backend="gateway"
                )
                additions = proposal.model_dump()
                save(attempt_dir / "proposal.json", additions)
                if staged_baskets and domain == "retail":
                    actual = {
                        tuple(sorted(item["item_id"] for item in row["items"]))
                        for row in additions["orders"].values()
                    }
                    planned = {tuple(sorted(basket.values())) for basket in active_plan.baskets}
                    if actual != planned:
                        raise ValueError(
                            f"Orders must copy the checked model plan. Missing baskets: {sorted(planned - actual)}; unexpected: {sorted(actual - planned)}"
                        )
                with commit_lock:
                    result = commit(batch, additions)
                    save(root / f"accepted-{batch:03d}.json", additions)
                    save(attempt_dir / "validation.json", result)
                    attempts.append({"batch": batch, "attempt": attempt, "passed": True})
                print(f"{domain}: accepted batch {batch + 1}/{batches}", flush=True)
                return
            except (ValueError, KeyError, TypeError, ArithmeticError) as exc:
                message = str(exc)[:5000]
                save(attempt_dir / "validation.json", {"passed": False, "error": message})
                with commit_lock:
                    attempts.append(
                        {"batch": batch, "attempt": attempt, "passed": False, "error": message}
                    )
                if message.startswith("Basket plan"):
                    planning_error = "\nFix this plan error: " + message
                    active_plan = None
                feedback = (
                    "\nThe preceding proposal failed validation. Generate the FULL batch again, fixing: "
                    + message
                    + (
                        "\nPreceding proposal to correct:\n" + json.dumps(additions)
                        if additions
                        else ""
                    )
                )
                print(f"{domain}: retry batch {batch + 1}, {message[:180]}", flush=True)
        return f"Batch {batch} exhausted its attempts; inspect retained proposals"

    with ThreadPoolExecutor(max_workers=workers) as pool:
        failures = [
            error
            for error in pool.map(
                generate_batch, (b for b in range(batches) if b not in accepted_batches)
            )
            if error
        ]
    if failures:
        raise ValueError("; ".join(failures) + "; accepted checkpoints are retained for --resume")
    # Freeze in batch order so concurrent completion does not change snapshot bytes.
    combined = {table: {} for table in original}
    for batch in range(batches):
        checkpoint = db_model.model_validate_json(
            (root / f"accepted-{batch:03d}.json").read_text()
        ).model_dump()
        for table, rows in checkpoint.items():
            combined[table].update(rows)
    current = merge(original, combined)
    db_model.model_validate(current)
    result = audit(original, combined, domain)
    if not result["passed"]:
        raise ValueError("Combined expansion failed validation: " + "; ".join(result["errors"]))
    cohort_quality = customer_quality(original, combined)
    if not cohort_quality["passed"]:
        raise ValueError("Final customer quality failed: " + "; ".join(cohort_quality["errors"]))
    save(root / "additions.json", combined)
    save(root / "expanded.json", current)
    report = {
        "status": "awaiting_human_review",
        "domain": domain,
        "generator_backend": "gateway",
        "source_repository": "https://github.com/sierra-research/tau2-bench",
        "source_revision": revision,
        "source_checkout": str(checkout),
        "original_hash": digest(original),
        "expanded_hash": digest(current),
        "additions_hash": digest(combined),
        "counts_original": {k: len(v) for k, v in original.items()},
        "counts_added": {k: len(v) for k, v in combined.items()},
        "counts_expanded": {k: len(v) for k, v in current.items()},
        "selected_source_task_ids": chosen,
        "tasks_hash": digest(tasks),
        "validation": {**result, "upstream_schema_passed": True},
        "customer_quality": cohort_quality,
        "diversity": environment_diversity(original, combined, domain),
        "generation_config": configuration,
        "attempts": attempts,
        "reference_solution_replay": "not_run_pending_human_review",
        "fresh_solver": "not_run_pending_human_review",
        "human_approved": False,
        "training_ready": False,
        "scope": "Additive environment expansion with unchanged source tasks. No new task distribution, training split, solver success, or official benchmark score is claimed.",
    }
    save(root / "report.json", report)
    write_review(root, combined, report)
    return report


def write_review(root, additions, report):
    domain = report["domain"]
    lines = [
        f"# DeepSeek-generated {domain} expansion",
        "",
        "Status: awaiting your review.",
        "",
        "The generator wrote the new records; code checked them without repairing accepted records.",
        "Original records and selected source tasks are unchanged.",
        "Reference replay and fresh-model solving have not run.",
        "",
        "## Generated cohort",
        "",
    ]
    for table, rows in additions.items():
        lines.append(f"- {len(rows)} new {table} records.")
    lines += [
        "",
        "## What to review",
        "",
        "Check identity and address plausibility, variety, linked histories, and whether the additions create useful difficulty for the source tasks.",
        "The small additive cohort preserves existing rows but may be irrelevant to a particular source task.",
        "Adding airline flights may change search alternatives even when original rows are untouched.",
        "Structural success does not establish that tasks remain solvable or that the generated data is realistic.",
        "",
        "## New customers",
        "",
        "| ID | Name | Email | Linked records |",
        "| --- | --- | --- | --- |",
    ]
    linked = "orders" if domain == "retail" else "reservations"
    for uid, user in additions["users"].items():
        name = user["name"]["first_name"] + " " + user["name"]["last_name"]
        lines.append(f"| {uid} | {name} | {user['email']} | {', '.join(user[linked])} |")
    if domain == "retail":
        lines += [
            "",
            "## New orders",
            "",
            "| ID | Status | Basket | Paid | Refunded |",
            "| --- | --- | --- | --- | --- |",
        ]
        for oid, order in additions["orders"].items():
            paid = sum(
                p["amount"] for p in order["payment_history"] if p["transaction_type"] == "payment"
            )
            refunded = sum(
                p["amount"] for p in order["payment_history"] if p["transaction_type"] == "refund"
            )
            lines.append(
                f"| {oid} | {order['status']} | {', '.join(i['name'] for i in order['items'])} | ${paid:.2f} | ${refunded:.2f} |"
            )
    else:
        lines += [
            "",
            "## New reservations",
            "",
            "| ID | Route | Cabin | Passengers | Insurance | Paid |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for rid, row in additions["reservations"].items():
            paid = sum(p["amount"] for p in row["payment_history"])
            lines.append(
                f"| {rid} | {row['origin']} to {row['destination']} | {row['cabin']} | {len(row['passengers'])} | {row['insurance']} | ${paid:.2f} |"
            )
    rejected = sum(not a["passed"] for a in report["attempts"])
    lines += [
        "",
        "## Validation",
        "",
        "Upstream database-schema validation and custom linkage/financial checks passed for the accepted records.",
        f"Rejected generation attempts retained for inspection: {rejected}.",
        "No model solutions were generated or executed at this stage.",
        "",
        "## Files",
        "",
        "- [Generated records](additions.json)",
        "- [Expanded database](expanded.json)",
        "- [Original database](original.json)",
        "- [Validation and provenance](report.json)",
        "- [Selected original tasks](tasks.json)",
        "- [Tool definitions](tools.json)",
        "",
    ]
    (root / "review.md").write_text("\n".join(lines))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--domain", choices=["retail", "airline"], required=True)
    parser.add_argument("--batches", type=int, choices=range(1, 501), default=3)
    parser.add_argument("--users-per-batch", type=int, choices=range(2, 11, 2), default=2)
    parser.add_argument("--workers", type=int, choices=range(1, 9), default=1)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    print(
        json.dumps(
            run(
                args.checkout,
                args.output,
                args.domain,
                args.batches,
                args.users_per_batch,
                args.workers,
                args.resume,
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
