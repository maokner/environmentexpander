"""Lossless conversion between native tau2 telecom state and a normalized SQLite database.

The native state is the raw document the pinned ``TelecomDB`` loads: lists of plans,
devices, lines, customers and bills, with nested payment methods, line-item lists, and
customer ``line_ids`` and ``bill_ids`` lists. The SQLite form keeps every native field,
records list order in ``position`` columns, and turns nested lists into child tables.

One column is derived rather than stored natively: ``bill_line_item.line_id`` names the
customer line that an item's description refers to ("... - Line 555-123-2001"). It is
recomputed from native data on every import and dropped on export, so both directions
remain lossless. Native shapes the schema cannot represent exactly are rejected rather
than silently changed.
"""

import json
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE plan (
  plan_id TEXT PRIMARY KEY CHECK (plan_id LIKE 'P%'),
  position INTEGER NOT NULL UNIQUE,
  name TEXT NOT NULL,
  data_limit_gb REAL NOT NULL,
  price_per_month REAL NOT NULL,
  data_refueling_price_per_gb REAL NOT NULL
);
CREATE TABLE device (
  device_id TEXT PRIMARY KEY CHECK (device_id LIKE 'D%'),
  position INTEGER NOT NULL UNIQUE,
  device_type TEXT NOT NULL CHECK (device_type IN ('phone', 'router', 'tablet', 'watch', 'other')),
  model TEXT NOT NULL,
  imei TEXT,
  is_esim_capable INTEGER NOT NULL CHECK (is_esim_capable IN (0, 1)),
  activated INTEGER NOT NULL CHECK (activated IN (0, 1)),
  activation_date TEXT,
  last_esim_transfer_date TEXT
);
CREATE TABLE customer (
  customer_id TEXT PRIMARY KEY,
  position INTEGER NOT NULL UNIQUE,
  full_name TEXT NOT NULL,
  date_of_birth TEXT NOT NULL,
  email TEXT NOT NULL,
  phone_number TEXT NOT NULL UNIQUE,
  street TEXT NOT NULL,
  city TEXT NOT NULL,
  state TEXT NOT NULL,
  zip_code TEXT NOT NULL,
  account_status TEXT NOT NULL
    CHECK (account_status IN ('Active', 'Suspended', 'Pending Verification', 'Closed')),
  created_at TEXT NOT NULL,
  last_extension_date TEXT,
  goodwill_credit_used_this_year REAL NOT NULL
);
CREATE TABLE payment_method (
  customer_id TEXT NOT NULL REFERENCES customer(customer_id),
  position INTEGER NOT NULL,
  method_type TEXT NOT NULL CHECK (method_type IN ('Credit Card', 'Debit Card', 'PayPal')),
  account_number_last_4 TEXT NOT NULL,
  expiration_date TEXT NOT NULL,
  PRIMARY KEY (customer_id, position)
);
CREATE TABLE line (
  line_id TEXT PRIMARY KEY CHECK (line_id LIKE 'L%'),
  position INTEGER NOT NULL UNIQUE,
  customer_id TEXT REFERENCES customer(customer_id),
  customer_position INTEGER,
  phone_number TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL CHECK (status IN ('Active', 'Suspended', 'Pending Activation', 'Closed')),
  plan_id TEXT NOT NULL REFERENCES plan(plan_id),
  device_id TEXT UNIQUE REFERENCES device(device_id),
  data_used_gb REAL NOT NULL,
  data_refueling_gb REAL NOT NULL,
  roaming_enabled INTEGER NOT NULL CHECK (roaming_enabled IN (0, 1)),
  contract_end_date TEXT,
  last_plan_change_date TEXT,
  last_sim_replacement_date TEXT,
  suspension_start_date TEXT,
  UNIQUE (customer_id, customer_position),
  CHECK ((customer_id IS NULL) = (customer_position IS NULL))
);
CREATE TABLE bill (
  bill_id TEXT PRIMARY KEY CHECK (bill_id LIKE 'B%'),
  position INTEGER NOT NULL UNIQUE,
  customer_id TEXT NOT NULL REFERENCES customer(customer_id),
  customer_position INTEGER NOT NULL,
  period_start TEXT NOT NULL,
  period_end TEXT NOT NULL,
  issue_date TEXT NOT NULL,
  total_due REAL NOT NULL,
  due_date TEXT NOT NULL,
  status TEXT NOT NULL
    CHECK (status IN ('Draft', 'Issued', 'Awaiting Payment', 'Paid', 'Overdue', 'Disputed')),
  UNIQUE (customer_id, customer_position),
  UNIQUE (customer_id, period_start)
);
CREATE TABLE bill_line_item (
  bill_id TEXT NOT NULL REFERENCES bill(bill_id),
  position INTEGER NOT NULL,
  line_id TEXT REFERENCES line(line_id),
  description TEXT NOT NULL,
  amount REAL NOT NULL,
  date TEXT NOT NULL,
  item_type TEXT NOT NULL,
  PRIMARY KEY (bill_id, position)
);
"""

FIELDS = {
    "plan": ["plan_id", "name", "data_limit_gb", "price_per_month", "data_refueling_price_per_gb"],
    "device": [
        "device_id",
        "device_type",
        "model",
        "imei",
        "is_esim_capable",
        "activated",
        "activation_date",
        "last_esim_transfer_date",
    ],
    "customer": [
        "customer_id",
        "full_name",
        "date_of_birth",
        "email",
        "phone_number",
        "account_status",
        "created_at",
        "last_extension_date",
        "goodwill_credit_used_this_year",
    ],
    "payment_method": ["method_type", "account_number_last_4", "expiration_date"],
    "line": [
        "line_id",
        "phone_number",
        "status",
        "plan_id",
        "device_id",
        "data_used_gb",
        "data_refueling_gb",
        "roaming_enabled",
        "contract_end_date",
        "last_plan_change_date",
        "last_sim_replacement_date",
        "suspension_start_date",
    ],
    "bill": [
        "bill_id",
        "customer_id",
        "period_start",
        "period_end",
        "issue_date",
        "total_due",
        "due_date",
        "status",
    ],
    "bill_line_item": ["description", "amount", "date", "item_type"],
}
ADDRESS = ["street", "city", "state", "zip_code"]
BOOLEAN = {"is_esim_capable", "activated", "roaming_enabled"}
TABLES = ["plan", "device", "customer", "payment_method", "line", "bill", "bill_line_item"]
NATIVE = {
    "plans": "plan",
    "devices": "device",
    "lines": "line",
    "customers": "customer",
    "bills": "bill",
}


# Field defaults of the pinned native models, applied when a native record omits them.
DEFAULTS = {
    "devices": {"activated": False},
    "lines": {
        "status": "Pending Activation",
        "data_used_gb": 0.0,
        "data_refueling_gb": 0.0,
        "roaming_enabled": False,
    },
    "customers": {
        "account_status": "Pending Verification",
        "created_at": "2025-01-01",
        "goodwill_credit_used_this_year": 0.0,
        "payment_methods": [],
        "line_ids": [],
        "bill_ids": [],
    },
    "bills": {"status": "Draft", "line_items": []},
}


class Unrepresentable(ValueError):
    """A native state the normalized schema cannot hold without changing it."""


def referenced_line(item, lines):
    """The customer line named at the end of a line-item description, if exactly one."""
    matches = [
        line["line_id"]
        for line in lines
        if item["description"].endswith(f" - Line {line['phone_number']}")
    ]
    return matches[0] if len(matches) == 1 else None


def _value(field, value):
    return int(value) if field in BOOLEAN else value


def native_to_sqlite(native, path):
    """Write native telecom state to a new SQLite database."""
    path = Path(path)
    if path.exists():
        raise FileExistsError(path)
    extra = set(native) - set(NATIVE)
    if extra:
        raise Unrepresentable(f"Unknown native collections: {sorted(extra)}")
    native = normalize(native)
    lines = {line["line_id"]: line for line in native.get("lines", [])}
    bills = {bill["bill_id"]: bill for bill in native.get("bills", [])}
    if len(lines) != len(native.get("lines", [])) or len(bills) != len(native.get("bills", [])):
        raise Unrepresentable("Line and bill identifiers must be unique")
    line_owner, bill_owner = {}, {}
    for customer in native.get("customers", []):
        if len(set(customer["line_ids"])) != len(customer["line_ids"]):
            raise Unrepresentable(f"{customer['customer_id']}: repeated line_ids entry")
        for position, line_id in enumerate(customer["line_ids"]):
            if line_id not in lines or line_id in line_owner:
                raise Unrepresentable(f"{line_id}: missing line or listed by two customers")
            line_owner[line_id] = (customer["customer_id"], position)
        for position, bill_id in enumerate(customer["bill_ids"]):
            if bill_id not in bills or bill_id in bill_owner:
                raise Unrepresentable(f"{bill_id}: missing bill or listed by two customers")
            if bills[bill_id]["customer_id"] != customer["customer_id"]:
                raise Unrepresentable(f"{bill_id}: bill owner disagrees with bill_ids")
            bill_owner[bill_id] = position
    if set(bill_owner) != set(bills):
        raise Unrepresentable("Every bill must appear in its customer's bill_ids")
    customer_lines = {
        customer["customer_id"]: [lines[i] for i in customer["line_ids"]]
        for customer in native.get("customers", [])
    }
    db = sqlite3.connect(path)
    try:
        db.execute("PRAGMA foreign_keys = ON")
        db.executescript(SCHEMA)

        def insert(table, values):
            db.execute(
                f"INSERT INTO {table} ({', '.join(values)}) VALUES ({', '.join('?' for _ in values)})",
                list(values.values()),
            )

        for position, plan in enumerate(native.get("plans", [])):
            insert("plan", {"position": position} | {f: plan[f] for f in FIELDS["plan"]})
        for position, device in enumerate(native.get("devices", [])):
            insert(
                "device",
                {"position": position} | {f: _value(f, device.get(f)) for f in FIELDS["device"]},
            )
        for position, customer in enumerate(native.get("customers", [])):
            row = {f: customer.get(f) for f in FIELDS["customer"]}
            insert(
                "customer",
                {"position": position} | row | {f: customer["address"][f] for f in ADDRESS},
            )
            for index, method in enumerate(customer["payment_methods"]):
                insert(
                    "payment_method",
                    {"customer_id": customer["customer_id"], "position": index}
                    | {f: method[f] for f in FIELDS["payment_method"]},
                )
        for position, line in enumerate(native.get("lines", [])):
            owner, index = line_owner.get(line["line_id"], (None, None))
            row = {f: _value(f, line.get(f)) for f in FIELDS["line"]}
            insert(
                "line",
                {"position": position, "customer_id": owner, "customer_position": index} | row,
            )
        for position, bill in enumerate(native.get("bills", [])):
            insert(
                "bill",
                {"position": position, "customer_position": bill_owner[bill["bill_id"]]}
                | {f: bill[f] for f in FIELDS["bill"]},
            )
            for index, item in enumerate(bill["line_items"]):
                insert(
                    "bill_line_item",
                    {
                        "bill_id": bill["bill_id"],
                        "position": index,
                        "line_id": referenced_line(item, customer_lines[bill["customer_id"]]),
                    }
                    | {f: item[f] for f in FIELDS["bill_line_item"]},
                )
        if db.execute("PRAGMA foreign_key_check").fetchall():
            raise Unrepresentable("Native references point to missing records")
        db.commit()
    except Exception:
        db.close()
        path.unlink(missing_ok=True)
        raise
    db.close()
    exported = sqlite_to_native(path)
    if exported != native:
        path.unlink()
        raise Unrepresentable("Native state did not survive the SQLite round trip")
    return path


def normalize(native):
    """Native state as the exporter writes it: model defaults filled, absent fields absent."""
    return {
        key: [_strip(DEFAULTS.get(key, {}) | record) for record in native.get(key, [])]
        for key in NATIVE
    }


def _strip(record):
    result = {}
    for key, value in record.items():
        if value is None:
            continue
        if isinstance(value, list):
            value = [_strip(v) if isinstance(v, dict) else v for v in value]
        elif isinstance(value, dict):
            value = _strip(value)
        result[key] = value
    return result


def sqlite_to_native(path):
    """Reconstruct native telecom state, omitting absent optional fields."""
    db = sqlite3.connect(f"file:{Path(path)}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:

        def rows(sql, *args):
            return [dict(r) for r in db.execute(sql, args)]

        def clean(row, fields):
            return {
                f: bool(row[f]) if f in BOOLEAN else row[f] for f in fields if row[f] is not None
            }

        native = {"plans": [], "devices": [], "lines": [], "customers": [], "bills": []}
        native["plans"] = [
            clean(r, FIELDS["plan"]) for r in rows("SELECT * FROM plan ORDER BY position")
        ]
        native["devices"] = [
            clean(r, FIELDS["device"]) for r in rows("SELECT * FROM device ORDER BY position")
        ]
        native["lines"] = [
            clean(r, FIELDS["line"]) for r in rows("SELECT * FROM line ORDER BY position")
        ]
        for row in rows("SELECT * FROM customer ORDER BY position"):
            customer = clean(row, FIELDS["customer"])
            customer["address"] = {f: row[f] for f in ADDRESS}
            key = row["customer_id"]
            customer["payment_methods"] = [
                clean(r, FIELDS["payment_method"])
                for r in rows(
                    "SELECT * FROM payment_method WHERE customer_id = ? ORDER BY position", key
                )
            ]
            customer["line_ids"] = [
                r["line_id"]
                for r in rows(
                    "SELECT line_id FROM line WHERE customer_id = ? ORDER BY customer_position", key
                )
            ]
            customer["bill_ids"] = [
                r["bill_id"]
                for r in rows(
                    "SELECT bill_id FROM bill WHERE customer_id = ? ORDER BY customer_position", key
                )
            ]
            native["customers"].append(customer)
        for row in rows("SELECT * FROM bill ORDER BY position"):
            bill = clean(row, FIELDS["bill"])
            bill["line_items"] = [
                clean(r, FIELDS["bill_line_item"])
                for r in rows(
                    "SELECT * FROM bill_line_item WHERE bill_id = ? ORDER BY position",
                    row["bill_id"],
                )
            ]
            native["bills"].append(bill)
        return native
    finally:
        db.close()


def table_rows(path):
    """Every row of every table, for exact SQLite-level comparison."""
    with sqlite3.connect(f"file:{Path(path)}?mode=ro", uri=True) as db:
        return {
            table: sorted(
                (list(row) for row in db.execute(f"SELECT * FROM {table}")),
                key=lambda row: json.dumps(row, default=str),
            )
            for table in TABLES
        }
