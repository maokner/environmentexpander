"""Exercise expanded telecom state with the pinned native tau2 backend.

Harness contract: run with the pinned tau2 worker interpreter (runs/tau2-venv) as

    telecom_native_worker.py <seed-native.json> <expanded-native.json> <receipt.json>

The seed file is the native state the expansion started from; the expanded file is
exported from the expanded SQLite database. The worker loads both with the pinned
``TelecomDB`` model, checks that every seed record is unchanged, calls native read
tools on every generated record, applies native state-changing tools to generated
records, checks that each write changes only the records it should, reloads a fresh
copy to confirm reset, and exports the mutated native state back to SQLite.
"""

import json
import sys
import tempfile
from pathlib import Path

from tau2.domains.telecom.data_model import TelecomDB
from tau2.domains.telecom.tools import TelecomTools

from expander.telecom_native import native_to_sqlite, normalize, sqlite_to_native


def dump(model):
    return json.loads(model.model_dump_json())


def records(db):
    """Every native record keyed by collection and identifier."""
    keys = {
        "plans": "plan_id",
        "devices": "device_id",
        "lines": "line_id",
        "customers": "customer_id",
        "bills": "bill_id",
    }
    return {(name, item[key]): item for name, key in keys.items() for item in dump(db)[name]}


def changed(before, after):
    keys = set(before) | set(after)
    return sorted(
        f"{name}:{ident}"
        for name, ident in keys
        if before.get((name, ident)) != after.get((name, ident))
    )


def main(seed_path, expanded_path, receipt_path):
    seed_raw = json.loads(Path(seed_path).read_text())
    expanded_raw = json.loads(Path(expanded_path).read_text())
    seed = TelecomDB.model_validate(seed_raw)
    expanded = TelecomDB.model_validate(expanded_raw)
    pristine_hash = expanded.get_hash()
    receipt = {"checks": {}, "operations": [], "failures": []}

    def check(name, passed, detail=None):
        receipt["checks"][name] = {"passed": bool(passed), **({"detail": detail} if detail else {})}
        if not passed:
            receipt["failures"].append(name)

    # Native model round trip: the exported JSON is exactly what the model dumps.
    check(
        "native_model_accepts_export_losslessly",
        normalize(dump(expanded)) == normalize(expanded_raw),
    )
    seed_records = records(seed)
    expanded_records = records(expanded)
    untouched = [key for key, value in seed_records.items() if expanded_records.get(key) != value]
    check("seed_records_untouched", not untouched, untouched[:10])
    generated = {key: value for key, value in expanded_records.items() if key not in seed_records}
    counts = {}
    for name, _ in generated:
        counts[name] = counts.get(name, 0) + 1
    receipt["generated_records"] = counts

    tools = TelecomTools(expanded)
    customers = [v for (n, _), v in generated.items() if n == "customers"]
    lines = {v["line_id"]: v for (n, _), v in generated.items() if n == "lines"}
    bills = {v["bill_id"]: v for (n, _), v in generated.items() if n == "bills"}
    reads = {
        "get_customer_by_id": 0,
        "get_customer_by_phone": 0,
        "get_customer_by_name": 0,
        "get_details_by_id": 0,
        "get_bills_for_customer": 0,
        "get_data_usage": 0,
    }
    read_errors = []
    for customer in customers:
        ident = customer["customer_id"]
        try:
            assert tools.get_customer_by_id(ident).customer_id == ident
            reads["get_customer_by_id"] += 1
            assert tools.get_customer_by_phone(customer["phone_number"]).customer_id == ident
            reads["get_customer_by_phone"] += 1
            found = tools.get_customer_by_name(customer["full_name"], customer["date_of_birth"])
            assert [c.customer_id for c in found] == [ident]
            reads["get_customer_by_name"] += 1
            assert tools.get_details_by_id(ident).customer_id == ident
            reads["get_details_by_id"] += 1
            listed = tools.get_bills_for_customer(ident, limit=100)
            assert sorted(b.bill_id for b in listed) == sorted(customer["bill_ids"])
            reads["get_bills_for_customer"] += 1
            for line_id in customer["line_ids"]:
                line = tools.get_details_by_id(line_id)
                assert line.line_id == line_id
                assert tools.get_customer_by_phone(line.phone_number).customer_id == ident
                usage = tools.get_data_usage(ident, line_id)
                assert usage["data_used_gb"] == lines[line_id]["data_used_gb"]
                reads["get_details_by_id"] += 1
                reads["get_customer_by_phone"] += 1
                reads["get_data_usage"] += 1
                device = tools.get_details_by_id(line.device_id)
                assert device.device_id == line.device_id
                reads["get_details_by_id"] += 1
            for bill_id in customer["bill_ids"]:
                bill = tools.get_details_by_id(bill_id)
                assert bill.customer_id == ident
                assert round(sum(item.amount for item in bill.line_items), 2) == bill.total_due
                reads["get_details_by_id"] += 1
        except (AssertionError, ValueError) as exc:
            read_errors.append(f"{ident}: {type(exc).__name__} {exc}")
    receipt["reads"] = reads
    check("native_reads_on_every_generated_record", not read_errors, read_errors[:10])

    def operate(name, call, expect_changed, expect_error=None):
        before = records(expanded)
        entry = {"tool": name}
        try:
            result = call()
            entry["result"] = json.loads(
                json.dumps(
                    result, default=lambda o: dump(o) if hasattr(o, "model_dump_json") else str(o)
                )
            )
            entry["ok"] = expect_error is None
        except ValueError as exc:
            entry["error"] = str(exc)
            entry["ok"] = expect_error is not None and expect_error in str(exc)
        after = records(expanded)
        entry["changed_records"] = changed(before, after)
        if entry["changed_records"] != sorted(expect_changed):
            entry["ok"] = False
            entry["expected_changes"] = sorted(expect_changed)
        receipt["operations"].append(entry)
        if not entry["ok"]:
            receipt["failures"].append(f"operation {name}")
        return entry

    by_count = {}
    for customer in customers:
        by_count.setdefault(len(customer["bill_ids"]), []).append(customer)

    def first_line(customer, status):
        return next(
            (i for i in customer["line_ids"] if tools._get_line_by_id(i).status.value == status),
            None,
        )

    three = next(c for c in by_count[3] if first_line(c, "Active"))
    active = first_line(three, "Active")
    cid = three["customer_id"]
    receipt["subjects"] = {"three_bill_customer": cid, "active_line": active}
    operate(
        "suspend_line", lambda: tools.suspend_line(cid, active, "traveling"), [f"lines:{active}"]
    )
    line = tools._get_line_by_id(active)
    check(
        "suspend_sets_status_and_date",
        line.status.value == "Suspended" and line.suspension_start_date is not None,
    )
    operate(
        "suspend_line again (rejected)",
        lambda: tools.suspend_line(cid, active, "again"),
        [],
        "must be active",
    )
    operate("resume_line", lambda: tools.resume_line(cid, active), [f"lines:{active}"])
    check("resume_clears_suspension", tools._get_line_by_id(active).suspension_start_date is None)
    roaming = tools._get_line_by_id(active).roaming_enabled
    first, second = (
        ("disable_roaming", "enable_roaming") if roaming else ("enable_roaming", "disable_roaming")
    )
    operate(first, lambda: getattr(tools, first)(cid, active), [f"lines:{active}"])
    operate(second, lambda: getattr(tools, second)(cid, active), [f"lines:{active}"])
    draft = next(b for b in three["bill_ids"] if bills[b]["status"] == "Draft")
    before_total = tools._get_bill_by_id(draft).total_due
    plan = tools._get_plan_by_id(tools._get_line_by_id(active).plan_id)
    operate(
        "refuel_data",
        lambda: tools.refuel_data(cid, active, 2.0),
        [f"lines:{active}", f"bills:{draft}"],
    )
    bill = tools._get_bill_by_id(draft)
    check(
        "refuel_charges_the_generated_draft_bill",
        abs(bill.total_due - (before_total + 2.0 * plan.data_refueling_price_per_gb)) < 1e-9
        and bill.line_items[-1].description.startswith("Data refueling"),
        {"bill": draft, "before": before_total, "after": bill.total_due},
    )
    issued = next(b for b in three["bill_ids"] if bills[b]["status"] == "Issued")
    operate(
        "send_payment_request", lambda: tools.send_payment_request(cid, issued), [f"bills:{issued}"]
    )
    check(
        "payment_request_sets_awaiting",
        tools._get_bill_by_id(issued).status.value == "Awaiting Payment",
    )
    paid = next(b for b in three["bill_ids"] if bills[b]["status"] == "Paid")
    operate(
        "send_payment_request second (rejected)",
        lambda: tools.send_payment_request(cid, paid),
        [],
        "already awaiting",
    )
    other = next(c for c in customers if c["customer_id"] != cid)
    operate(
        "suspend_line for another customer's line (rejected)",
        lambda: tools.suspend_line(other["customer_id"], active, "wrong owner"),
        [],
        "not found for customer",
    )
    single = next(c for c in by_count[1] if first_line(c, "Active"))
    sid, sline = single["customer_id"], first_line(single, "Active")
    receipt["subjects"].update(one_bill_customer=sid, overdue_line=sline)
    new_bill = "B-NATIVE-OVERDUE"
    operate(
        "suspend_line_for_overdue_bill",
        lambda: tools.suspend_line_for_overdue_bill(sid, sline, new_bill, False),
        [f"lines:{sline}", f"customers:{sid}", f"bills:{new_bill}"],
    )
    two = next(c for c in by_count[2] if first_line(c, "Active"))
    operate(
        "suspend_line_for_overdue_bill with an overdue bill (rejected)",
        lambda: tools.suspend_line_for_overdue_bill(
            two["customer_id"], first_line(two, "Active"), "B-X", False
        ),
        [],
        "already has an overdue bill",
    )
    after_ops = records(expanded)
    seed_after = [key for key, value in seed_records.items() if after_ops.get(key) != value]
    check("seed_records_untouched_after_writes", not seed_after, seed_after[:10])

    # Native state changes map back to SQLite and out again without loss.
    with tempfile.TemporaryDirectory() as work:
        mutated = Path(work) / "mutated.sqlite"
        state = dump(expanded)
        native_to_sqlite(state, mutated)
        check(
            "mutated_state_round_trips_through_sqlite",
            sqlite_to_native(mutated) == normalize(state),
        )

    fresh = TelecomDB.model_validate(json.loads(Path(expanded_path).read_text()))
    check(
        "fresh_reload_restores_pristine_state",
        fresh.get_hash() == pristine_hash != expanded.get_hash(),
    )
    receipt["pristine_hash"] = pristine_hash
    receipt["passed"] = not receipt["failures"]
    Path(receipt_path).write_text(json.dumps(receipt, indent=2, default=str) + "\n")
    print(
        json.dumps({"passed": receipt["passed"], "failures": receipt["failures"], "reads": reads})
    )
    return 0 if receipt["passed"] else 1


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:4]))
