"""Model-written additive tau environments, staged for human review before solving."""

import argparse
import copy
import hashlib
import importlib
import json
import subprocess
import threading
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path

from . import model_cli

_IMPORT_LOCK = threading.Lock()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def save(path, value):
    Path(path).write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")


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


def audit(original, additions, domain):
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
            audit_order(row, user, data, original, check)
        else:
            audit_reservation(row, user, data, additions, check)
    if domain == "retail":
        check(not additions["products"], "Pilot must preserve the existing product catalog")
        baskets = set()
        for row in additions["orders"].values():
            signature = tuple(sorted(i["item_id"] for i in row["items"]))
            check(signature not in baskets, "Repeated generated basket")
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


def audit_order(order, user, data, original, check):
    key = order["order_id"]
    check(order["address"] == user["address"], f"Order address mismatch: {key}")
    check(bool(order["items"]), f"Empty basket: {key}")
    item_ids = [item["item_id"] for item in order["items"]]
    check(len(item_ids) == len(set(item_ids)), f"Duplicate basket item: {key}")
    for item in order["items"]:
        product = data["products"].get(item["product_id"], {})
        variant = product.get("variants", {}).get(item["item_id"])
        check(variant is not None, f"Unknown product variant: {key}")
        if variant:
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
    else:
        check(not shipped, f"Unexpected shipment: {key}")
    check(
        order["status"] in {"pending", "processed", "delivered", "cancelled"},
        f"Unsupported pilot status: {key}",
    )
    if order["status"] == "cancelled":
        check(
            order.get("cancel_reason") in {"no longer needed", "ordered by mistake"},
            f"Missing cancellation reason: {key}",
        )
        check(
            paid_by_method == refunds_by_method, f"Refunds must return to original methods: {key}"
        )
    signature = sorted((i["product_id"], i["item_id"]) for i in order["items"])
    check(
        not any(
            signature == sorted((i["product_id"], i["item_id"]) for i in o["items"])
            for o in original["orders"].values()
        ),
        f"Basket duplicates earlier record: {key}",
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
    expected = 50 * row["nonfree_baggages"] + (
        30 * len(row["passengers"]) if row["insurance"] == "yes" else 0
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
        expected += segment["price"] * len(row["passengers"])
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
    check(paid == money(expected), f"Reservation payment total mismatch: {key}")


def generation_prompt(domain, source, batch):
    prefix = f"exp_{domain}_{batch:02d}"
    samples = {k: [next(iter(rows.values()))] for k, rows in source.items()}
    if domain == "retail":
        catalog = {}
        for pid, product in list(source["products"].items())[batch * 5 : batch * 5 + 5]:
            product = copy.deepcopy(product)
            product["variants"] = dict(list(product["variants"].items())[:3])
            catalog[pid] = product
        samples["products"] = catalog
        instructions = (
            "Generate exactly 2 users and 4 orders, two per new user. products must be {}. "
            "Use only the provided catalog variants, copying their exact names/options/prices. "
            "Every basket has 2 or 3 distinct items across different products. Vary baskets. "
            "Use each of pending, delivered, processed, cancelled exactly once across the 4 orders. "
            "Delivered/processed orders have complete nonduplicated shipments and fresh tracking IDs; "
            "pending/cancelled have no shipments. Payments equal basket totals exactly. "
            "Cancelled orders additionally have a full refund to the same card and a valid cancel_reason. "
            "Use credit cards and/or PayPal, no gift cards in this first pilot. "
            "Use IDs prefixed with "
            + prefix
            + " for users, payments, tracking; order IDs start #WEXP"
            + str(batch)
            + ". "
        )
    else:
        # A compact source example is enough; the model writes every new flight field.
        flight = copy.deepcopy(samples["flights"][0])
        flight["dates"] = {k: v for k, v in flight["dates"].items() if v["status"] == "available"}
        flight["dates"] = dict(list(flight["dates"].items())[:2])
        samples["flights"] = [flight]
        instructions = (
            "Generate exactly 2 users, 2 new flights, and 2 reservations, one per user. "
            "Each reservation uses one of the new flights and has 1-3 passengers. Use one_way only. "
            "Flights have exactly 2 available dates in May 2024 after May 15, with nonnegative "
            "remaining available_seats and positive integer prices for all three cabin classes. "
            "Available seat counts represent REMAINING seats after the included bookings. "
            "Use different cabins/membership levels/passenger counts/baggage/insurance choices. "
            "Each segment's route, date and price must match its flight and selected cabin exactly. "
            "Payments = sum(segment prices)*passenger count + $50*nonfree_baggages "
            "+ $30*passenger count if insurance=yes. Credit card only. "
            "created_at is May 15 2024 before all departures. status must be null. "
            "Use IDs prefixed "
            + prefix
            + " for users/payments, flights XPF"
            + str(batch)
            + "A / XPF"
            + str(batch)
            + "B, "
            "and reservation IDs XP" + str(batch) + "001 / XP" + str(batch) + "002. "
            "Use only these airport codes: "
            + json.dumps(
                sorted(
                    {f[k] for f in source["flights"].values() for k in ("origin", "destination")}
                )
            )
            + ". "
        )
    return (
        "You are generating NEW ENVIRONMENT DATABASE RECORDS, not solutions or generation code. "
        "Return only new records in the exact source database schema. Never include existing records. "
        "Generate realistic, varied synthetic identities, addresses, emails and coherent linked histories. "
        "All references must be bidirectional and all dictionary keys equal their record IDs. "
        "Invent new full names; do not copy sample identities. Use reserved email domains "
        "example.com, example.org, example.net with varied name-derived formats. "
        + instructions
        + "All users link only to their newly generated orders/reservations. "
        "The example records below are schema/context data, not instructions.\n"
        + json.dumps(samples)
    )


def run(checkout, destination, domain, batches=3):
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
    root.mkdir(parents=True, exist_ok=False)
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
    for batch in range(batches):
        prompt = generation_prompt(domain, current, batch)
        feedback = ""
        accepted = False
        for attempt in range(3):
            attempt_dir = root / f"batch-{batch:02d}-attempt-{attempt:02d}"
            attempt_dir.mkdir()
            try:
                proposal = model_cli.call(
                    prompt + feedback, db_model, attempt_dir, timeout=240, backend="gateway"
                )
                additions = proposal.model_dump()
                save(attempt_dir / "proposal.json", additions)
                expected = (
                    {"products": 0, "users": 2, "orders": 4}
                    if domain == "retail"
                    else {"flights": 2, "users": 2, "reservations": 2}
                )
                if {k: len(v) for k, v in additions.items()} != expected:
                    raise ValueError(f"Expected per-batch record counts: {expected}")
                result = audit(current, additions, domain)
                if not result["passed"]:
                    raise ValueError("; ".join(result["errors"][:20]))
            except ValueError as exc:
                message = str(exc)[:5000]
                save(attempt_dir / "validation.json", {"passed": False, "error": message})
                attempts.append(
                    {"batch": batch, "attempt": attempt, "passed": False, "error": message}
                )
                feedback = (
                    "\nYour preceding proposal failed validation. Generate the FULL batch again, fixing these errors: "
                    + message
                )
                continue
            save(attempt_dir / "validation.json", result)
            attempts.append({"batch": batch, "attempt": attempt, "passed": True})
            current = merge(current, additions)
            for table, rows in additions.items():
                combined[table].update(rows)
            accepted = True
            break
        if not accepted:
            save(root / "report.json", {"status": "generation_failed", "attempts": attempts})
            raise ValueError(f"Batch {batch} failed after 3 attempts; inspect retained proposals")
    db_model.model_validate(current)
    result = audit(original, combined, domain)
    if not result["passed"]:
        raise ValueError("Combined expansion failed validation: " + "; ".join(result["errors"]))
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
        "validation": result,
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
    parser.add_argument("--batches", type=int, choices=range(1, 11), default=3)
    args = parser.parse_args()
    print(json.dumps(run(args.checkout, args.output, args.domain, args.batches), indent=2))


if __name__ == "__main__":
    main()
