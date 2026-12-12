"""Measure what writing our released datasets entirely with DeepSeek would cost.

For each released dataset, DeepSeek writes complete new parent bundles directly, the way
someone without our pipeline would: it gets the schema, the business rules, the reference
data the rows must point at and a few seed examples, and returns a batch of bundles. Every
returned bundle is checked with real checks (shape, references and foreign keys in a copy
of the released SQLite, arithmetic, catalog prices, and for retail the release audit plus
the tau2 data model and tools). Only accepted bundles count.

Measured tokens per accepted record are extrapolated to each full released size, priced,
and compared with the model spend our semi-programmatic pipeline actually logged for the
same releases. Our pipeline writes records in code with no model calls; it uses the model
only to draft reviewed vocabularies and to judge realism.

Run with the pinned tau2 interpreter, which retail validation needs:

    runs/tau2-venv/bin/python scripts/llm_baseline_cost.py generate \\
        --batches retail=1 chinook=1 banking=1 telecom=1 hotel=1
    runs/tau2-venv/bin/python scripts/llm_baseline_cost.py report

Model calls go only through expander.model_cli.call with the gateway backend. Each call
gets its own log directory under runs/cost-comparison-20261203/calls/, so every billed
call's usage is kept. Generation resumes from the batch files already written; asking for
more batches adds to the sample.
"""

import argparse
import json
import os
import re
import sqlite3
import statistics
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from expander import model_cli
from expander.spec import Model

OUT = ROOT / "runs/cost-comparison-20261203"
CHECKOUT = ROOT / "runs/tau2-upstream"
RETAIL_SEED = CHECKOUT / "data/tau2/domains/retail/db.json"
RETAIL_RELEASE = ROOT / "runs/retail-r5-20261203"
RELEASE = ROOT / "demos/pipeline/site/release"
HOTEL = ROOT / "demos/pipeline/site/explorer/downloads/hotel-hidden-rules"
SQLITE_RELEASES = {
    "chinook": (RELEASE / "inputs/chinook.sqlite", RELEASE / "chinook/dataset.sqlite"),
    "banking": (
        RELEASE / "inputs/bank-ownership-projection.sqlite",
        RELEASE / "banking/dataset.sqlite",
    ),
    "telecom": (
        ROOT / "runs/telecom-native-20261119/seed/telecom.sqlite",
        ROOT / "demos/pipeline/site/acceptance-20261119/telecom-expanded-20261119.sqlite",
    ),
    "hotel": (HOTEL / "seed.sqlite", HOTEL / "expanded.sqlite"),
}
BUNDLES_PER_CALL = 10
ATTEMPTS = 3
WORKERS = 8
CALL_TIMEOUT = 900

# USD per million tokens. Third-party listings checked on December 3, 2026, not DeepSeek's
# own pricing page. Flash cache hits at $0.03 are an assumption; Pro cache hits use the
# same 10% ratio, also an assumption.
PRICES = {
    "deepseek_v4_1_flash": {"input_cache_miss": 0.30, "input_cache_hit": 0.03, "output": 1.20},
    "deepseek_v4_pro": {"input_cache_miss": 1.32, "input_cache_hit": 0.132, "output": 3.96},
}
PRICE_NOTES = [
    (
        "DeepSeek V4.1 Flash: $0.30 per million input tokens and $1.20 per million output tokens "
        "(peak list prices)."
    ),
    (
        "DeepSeek V4 Pro: $1.32 per million input tokens and $3.96 per million output tokens, "
        "shown as a stronger-model reference."
    ),
    (
        "These prices come from third-party listings checked on December 3, 2026, not from "
        "DeepSeek's own pricing page."
    ),
    (
        "Assumption: input tokens the provider reports as cache hits cost $0.03 per million on "
        "Flash and $0.132 per million (the same 10% ratio) on Pro."
    ),
    "All measured calls used the configured gateway model deepseek-flash.",
]


# ---------------------------------------------------------------------------- helpers


def cents(value):
    amount = Decimal(str(value))
    if not amount.is_finite() or amount != amount.quantize(Decimal("0.01")):
        raise ValueError("amount has more than two decimals")
    return int(amount * 100)


def compact(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def is_date(value, with_time=False):
    try:
        (datetime if with_time else date).fromisoformat(value)
        return True
    except (TypeError, ValueError):
        return False


def tokens(usage):
    """Normalize provider usage into prompt, completion and cache hit and miss counts."""
    usage = usage or {}
    prompt = int(usage.get("prompt_tokens") or 0)
    completion = int(usage.get("completion_tokens") or 0)
    hit = usage.get("prompt_cache_hit_tokens")
    if hit is None:
        details = usage.get("prompt_tokens_details")
        hit = details.get("cached_tokens") if isinstance(details, dict) else 0
    hit = int(hit or 0)
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "cache_hit_tokens": hit,
        "cache_miss_tokens": prompt - hit,
    }


def add(total, part, scale=1.0):
    for key, value in part.items():
        total[key] = total.get(key, 0) + value * scale
    return total


def price(counts, rates):
    return (
        counts.get("cache_miss_tokens", 0) * rates["input_cache_miss"]
        + counts.get("cache_hit_tokens", 0) * rates["input_cache_hit"]
        + counts.get("completion_tokens", 0) * rates["output"]
    ) / 1e6


def priced(counts):
    return {name: round(price(counts, rates), 6) for name, rates in PRICES.items()}


class Sql:
    """An in-memory copy of a released SQLite database with foreign keys enforced."""

    def __init__(self, path):
        source = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        self.db = sqlite3.connect(":memory:", isolation_level=None)
        source.backup(self.db)
        source.close()
        self.db.execute("PRAGMA foreign_keys=ON")

    def rows(self, query):
        return self.db.execute(query).fetchall()

    def insert(self, rows, keep):
        """Insert one bundle atomically; keep it only if every insert and check passes."""
        self.db.execute("SAVEPOINT bundle")
        error = None
        try:
            for table, row in rows:
                columns = ", ".join(f'"{c}"' for c in row)
                marks = ", ".join("?" for _ in row)
                self.db.execute(
                    f'INSERT INTO "{table}" ({columns}) VALUES ({marks})', list(row.values())
                )
        except (sqlite3.Error, OverflowError) as exc:
            error = f"sqlite: {exc}"
        if error or not keep:
            self.db.execute("ROLLBACK TO bundle")
        self.db.execute("RELEASE bundle")
        return error

    def final_checks(self):
        return {
            "integrity_check": [r[0] for r in self.rows("PRAGMA integrity_check")],
            "foreign_key_violations": len(self.rows("PRAGMA foreign_key_check")),
        }


def release_rows(seed, expanded):
    """Generated rows per table: expanded rows minus the preserved seed rows."""
    a, b = sqlite3.connect(seed), sqlite3.connect(expanded)
    tables = [
        t
        for (t,) in b.execute(
            "select name from sqlite_master where type='table' and name not like 'sqlite_%'"
        )
    ]
    counts = {}
    for table in tables:
        added = (
            b.execute(f'select count(*) from "{table}"').fetchone()[0]
            - a.execute(f'select count(*) from "{table}"').fetchone()[0]
        )
        if added:
            counts[table] = added
    return counts


# ---------------------------------------------------------------------------- retail


class RetailName(Model):
    first_name: str
    last_name: str


class RetailAddress(Model):
    address1: str
    address2: str
    city: str
    country: str
    state: str
    zip: str


class RetailPayment(Model):
    source: Literal["credit_card", "paypal", "gift_card"]
    id: str
    brand: str | None = None
    last_four: str | None = None
    balance: float | None = None


class RetailItem(Model):
    name: str
    product_id: str
    item_id: str
    price: float
    options: dict[str, str]


class RetailFulfillment(Model):
    tracking_id: list[str]
    item_ids: list[str]


class RetailTransaction(Model):
    transaction_type: Literal["payment", "refund"]
    amount: float
    payment_method_id: str


class RetailOrder(Model):
    order_id: str
    address: RetailAddress
    items: list[RetailItem]
    status: str
    fulfillments: list[RetailFulfillment]
    payment_history: list[RetailTransaction]
    cancel_reason: str | None = None


class RetailCustomer(Model):
    user_id: str
    name: RetailName
    address: RetailAddress
    email: str
    payment_methods: list[RetailPayment]
    orders: list[RetailOrder]


class RetailBatch(Model):
    customers: list[RetailCustomer]


def retail_native(customer):
    """Convert a nested model bundle into native tau2 user and order records."""
    user_id = customer["user_id"]
    methods = {}
    for method in customer["payment_methods"]:
        native = {"source": method["source"], "id": method["id"]}
        if method["source"] == "credit_card":
            native.update(brand=method.get("brand"), last_four=method.get("last_four"))
        elif method["source"] == "gift_card":
            native["balance"] = method.get("balance")
        methods[method["id"]] = {k: v for k, v in native.items() if v is not None}
    orders = {}
    for order in customer["orders"]:
        native = {
            "order_id": order["order_id"],
            "user_id": user_id,
            "address": order["address"],
            "items": order["items"],
            "status": order["status"],
            "fulfillments": order["fulfillments"],
            "payment_history": order["payment_history"],
        }
        if order.get("cancel_reason") is not None:
            native["cancel_reason"] = order["cancel_reason"]
        orders[order["order_id"]] = native
    user = {
        "user_id": user_id,
        "name": customer["name"],
        "address": customer["address"],
        "email": customer["email"],
        "payment_methods": methods,
        "orders": [o["order_id"] for o in customer["orders"]],
    }
    return user, orders


def retail_rows(users, orders):
    """Native retail rows as a normalized SQLite schema would hold them."""
    users, orders = list(users), list(orders)
    return {
        "users": len(users),
        "payment_methods": sum(len(u["payment_methods"]) for u in users),
        "orders": len(orders),
        "order_items": sum(len(o["items"]) for o in orders),
        "fulfillments": sum(len(o["fulfillments"]) for o in orders),
        "payment_transactions": sum(len(o["payment_history"]) for o in orders),
    }


class Retail:
    name = "retail"
    # Sensitivity: the acceptance rate if this release gate were waived for LLM-written rows.
    waivable = frozenset({"full name repeats a seed or earlier customer"})
    parent = "customer"
    output_model = RetailBatch
    release_label = "tau2 retail, December 3 release (retail-r5-20261203)"

    def __init__(self):
        self.seed = json.loads(RETAIL_SEED.read_text())

    def release(self):
        additions = json.loads((RETAIL_RELEASE / "retail/additions.json").read_text())
        tables = retail_rows(additions["users"].values(), additions["orders"].values())
        return {"parents": tables["users"], "records": sum(tables.values()), "tables": tables}

    def static_prompt(self):
        lines = []
        for product in self.seed["products"].values():
            lines.append(f"## {product['name']} | product_id {product['product_id']}")
            for v in product["variants"].values():
                lines.append(
                    f"{v['item_id']} | {v['price']} | {'available' if v['available'] else 'unavailable'}"
                    f" | {compact(v['options'])}"
                )
        examples = []
        wanted = [{"delivered", "cancelled"}, {"pending", "processed"}]
        for user in self.seed["users"].values():
            statuses = {self.seed["orders"][o]["status"] for o in user["orders"]}
            if wanted and wanted[0] <= statuses and len(user["payment_methods"]) > 1:
                wanted.pop(0)
                examples.append(
                    {
                        "user": user,
                        "orders": [self.seed["orders"][o] for o in user["orders"]],
                    }
                )
        return (
            f"Write {BUNDLES_PER_CALL} new customers for the tau2 retail store database, each "
            "with all of their payment methods and orders, as one JSON object matching the "
            "schema. Customers that break any rule are discarded.\n\n"
            "Rules:\n"
            "- user_id is the customer's lowercase first name, underscore, lowercase last name, "
            "underscore and four digits, like noah_brown_6181.\n"
            "- Names are realistic and varied US names. Never reuse a name from the examples or "
            "another customer; each full name must be unique.\n"
            "- email is unique and realistic at a real provider such as gmail.com, outlook.com, "
            "yahoo.com, icloud.com, proton.me or fastmail.com. Never use example.com.\n"
            "- address is a real-looking US address: address1 '<house number> <street>', "
            "address2 '' or a unit such as 'Suite 259' or 'Apt 4B', a real city, two-letter "
            "state, a matching 5-digit ZIP, and country 'USA'.\n"
            "- payment_methods: 1 to 4 per customer (about 67% one, 27% two, 5% three, 1% four). "
            "source is credit_card (with brand such as visa or mastercard and last_four of 4 "
            "digits), paypal (no other fields), or gift_card (with balance, a nonnegative amount "
            "with at most two decimals). Unused fields are null. id is the source, underscore "
            "and 7 digits, like credit_card_7815826 or gift_card_1234567. The 7 digits start "
            "with the batch prefix P given at the end.\n"
            "- orders: 0 to 9 per customer (about 13% none, 26% one, 28% two, 21% three, 12% "
            "four or more). order_id is '#W' and 7 digits that start with the batch prefix P.\n"
            "- Every order has 1 to 5 distinct catalog variants. Copy name, product_id, item_id, "
            "price and options exactly from the catalog below. Available and unavailable "
            "variants may both appear.\n"
            "- The order address is normally the customer's own address. It always has the "
            "same keys and the same country.\n"
            "- status is pending (42%), delivered (37%), processed (10%) or cancelled (10%).\n"
            "- payment_history has one 'payment' transaction whose amount equals the sum of the "
            "item prices to the cent, paid with one of the customer's own payment method ids. "
            "A cancelled order also has a 'refund' of the same amount to the same method, and "
            "cancel_reason 'no longer needed' or 'ordered by mistake'. Other orders have "
            "cancel_reason null.\n"
            "- fulfillments: none for pending orders. processed and delivered orders ship every "
            "item exactly once, in one fulfillment (or two for a split shipment), each with "
            "one 12-digit tracking id that starts with the batch prefix P. A cancelled order "
            "has no fulfillment or one that covers all of its items.\n"
            "- Every id is unique across the whole database.\n\n"
            "Catalog (each product, then one line per variant: item_id | price | availability "
            "| options):\n" + "\n".join(lines) + "\n\n"
            "Seed examples in native tau2 format. In your output, nest each customer's orders "
            "inside the customer, list payment methods as an array, and leave out the order "
            "user_id:\n" + "\n".join(compact(e) for e in examples) + "\n\n"
        )

    def prompt(self, k):
        if not hasattr(self, "_static"):
            self._static = self.static_prompt()
        return (
            self._static + f"Batch prefix P = {k:03d}. Return "
            f'{{"customers": [...]}} with exactly {BUNDLES_PER_CALL} customers.'
        )

    def bundles(self, output):
        return output["customers"]

    def validator(self):
        return RetailValidator(self.seed)


class RetailValidator:
    def __init__(self, seed):
        from expander.retail_generation import shape
        from expander.tau_expansion import components

        self.shape = shape
        self.seed = seed
        # The audit checks collisions with the seed. Collisions with earlier accepted
        # bundles are checked here with the same keys, which avoids re-copying a growing base.
        self.taken = {
            "user": set(),
            "order": set(),
            "email": set(),
            "identity": set(),
            "payment": set(),
            "tracking": set(),
        }
        self.model, self.toolkit = components("retail", CHECKOUT)
        self.shapes = {
            "user_id": {shape(k) for k in seed["users"]},
            "order_id": {shape(k) for k in seed["orders"]},
            "payment_id": {shape(p) for u in seed["users"].values() for p in u["payment_methods"]},
            "tracking_id": {
                shape(t)
                for o in seed["orders"].values()
                for f in o["fulfillments"]
                for t in f["tracking_id"]
            },
        }
        self.names = {
            (u["name"]["first_name"].casefold(), u["name"]["last_name"].casefold())
            for u in seed["users"].values()
        }

    def check(self, customer):
        from expander.tau_expansion import audit

        reasons, soft = [], {}
        user, orders = retail_native(customer)
        uid = user["user_id"]
        records = sum(retail_rows([user], orders.values()).values())
        if len(user["payment_methods"]) != len(customer["payment_methods"]):
            reasons.append("duplicate payment method id in bundle")
        if len(orders) != len(customer["orders"]):
            reasons.append("duplicate order id in bundle")
        identifiers = {
            "user_id": [uid],
            "order_id": list(orders),
            "payment_id": list(user["payment_methods"]),
            "tracking_id": [
                t for o in orders.values() for f in o["fulfillments"] for t in f["tracking_id"]
            ],
        }
        for kind, values in identifiers.items():
            if any(self.shape(v) not in self.shapes[kind] for v in values):
                reasons.append(f"{kind} format differs from the seed")
        name = (user["name"]["first_name"].casefold(), user["name"]["last_name"].casefold())
        if name in self.names:
            reasons.append("full name repeats a seed or earlier customer")
        if user["email"].casefold().endswith("@example.com"):
            reasons.append("placeholder example.com email")
        keys = {
            "user": [uid],
            "order": list(orders),
            "email": [user["email"].casefold()],
            "identity": [(*name, user["address"]["zip"])],
            "payment": list(user["payment_methods"]),
            "tracking": identifiers["tracking_id"],
        }
        for kind, values in keys.items():
            if any(v in self.taken[kind] for v in values):
                reasons.append(f"{kind} collides with an earlier accepted customer")
        additions = {"users": {uid: user}, "orders": orders, "products": {}}
        try:
            result = audit(self.seed, additions, "retail", unique_baskets=False, policy="seed")
            for error in result["errors"]:
                reasons.append("audit: " + error.split(":")[0])
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            message = str(exc).split(":")[0][:80]
            reasons.append(f"audit raised: {type(exc).__name__}: {message}")
        try:
            db = self.model.model_validate(
                {"products": self.seed["products"], "users": {uid: user}, "orders": orders}
            )
            tools = self.toolkit(db)
            tools.get_user_details(uid)
            for oid in orders:
                tools.get_order_details(oid)
        except (ValueError, KeyError, TypeError) as exc:  # pydantic and tool errors
            reasons.append(f"tau2 model or tools rejected: {type(exc).__name__}")
        reasons = list(dict.fromkeys(reasons))
        if not reasons:
            for kind, values in keys.items():
                self.taken[kind].update(values)
            self.names.add(name)
        return reasons, records, soft

    def finish(self):
        return {}


# ---------------------------------------------------------------------------- chinook


class ChinookLine(Model):
    InvoiceLineId: int
    TrackId: int
    UnitPrice: float
    Quantity: int


class ChinookInvoice(Model):
    InvoiceId: int
    CustomerId: int
    InvoiceDate: str
    BillingAddress: str | None
    BillingCity: str | None
    BillingState: str | None
    BillingCountry: str | None
    BillingPostalCode: str | None
    Total: float
    lines: list[ChinookLine]


class ChinookBatch(Model):
    invoices: list[ChinookInvoice]


CHINOOK_DATE = re.compile(r"\d{4}-\d\d-\d\d 00:00:00\Z")


class Chinook:
    name = "chinook"
    parent = "invoice"
    output_model = ChinookBatch
    release_label = "Chinook, November 18 release"

    def release(self):
        tables = release_rows(*SQLITE_RELEASES["chinook"])
        return {"parents": tables["Invoice"], "records": sum(tables.values()), "tables": tables}

    def static_prompt(self):
        seed = sqlite3.connect(SQLITE_RELEASES["chinook"][0])
        runs, start, current, previous = [], None, None, None
        for track, unit in seed.execute("select TrackId, UnitPrice from Track order by TrackId"):
            if unit != current:
                if current is not None:
                    runs.append(f"{start}-{previous}: {current}")
                start, current = track, unit
            previous = track
        runs.append(f"{start}-{previous}: {current}")
        customers = [
            " | ".join("" if v is None else str(v) for v in row)
            for row in seed.execute(
                "select CustomerId, FirstName || ' ' || LastName, Address, City, State, Country, "
                "PostalCode from Customer order by CustomerId"
            )
        ]
        examples = []
        for invoice_id in (1, 4, 98):
            cursor = seed.execute("select * from Invoice where InvoiceId=?", (invoice_id,))
            invoice = dict(zip([d[0] for d in cursor.description], cursor.fetchone()))
            cursor = seed.execute(
                "select InvoiceLineId, TrackId, UnitPrice, Quantity from InvoiceLine "
                "where InvoiceId=? order by InvoiceLineId",
                (invoice_id,),
            )
            invoice["lines"] = [
                dict(zip([d[0] for d in cursor.description], r)) for r in cursor.fetchall()
            ]
            examples.append(compact(invoice))
        schema = "\n".join(
            sql
            for (name, sql) in seed.execute(
                "select name, sql from sqlite_master where name in ('Invoice','InvoiceLine')"
            )
        )
        return (
            f"Write {BUNDLES_PER_CALL} new invoices, each with its invoice lines, for the "
            "Chinook music store SQLite database, as one JSON object matching the schema. "
            "Invoices that break any rule are discarded.\n\n"
            f"Schema:\n{schema}\n\n"
            "Rules:\n"
            "- InvoiceId and InvoiceLineId values come from the batch ranges given at the end "
            "and are unique.\n"
            "- CustomerId is an existing customer from the list below.\n"
            "- InvoiceDate is a date from 2021-01-01 to 2025-12-31 written as "
            "'YYYY-MM-DD 00:00:00'.\n"
            "- The billing fields copy the customer's Address, City, State, Country and "
            "PostalCode exactly (null where the customer has none).\n"
            "- An invoice has 1, 2, 4, 6, 9 or 14 lines (in the seed about 28% have 2 and the "
            "other counts about 14% each).\n"
            "- Each line buys one existing track: TrackId from 1 to 3503, UnitPrice equal to "
            "that track's catalog price below, Quantity 1.\n"
            "- Total equals the sum of UnitPrice times Quantity over the invoice's lines, "
            "rounded to cents.\n\n"
            "Track prices by TrackId range:\n" + "\n".join(runs) + "\n\n"
            "Customers (CustomerId | name | Address | City | State | Country | PostalCode):\n"
            + "\n".join(customers)
            + "\n\nSeed examples:\n"
            + "\n".join(examples)
            + "\n\n"
        )

    def prompt(self, k):
        if not hasattr(self, "_static"):
            self._static = self.static_prompt()
        invoice, line = 100000 + k * 100, 1000000 + k * 1000
        return (
            self._static + f"Batch {k}: InvoiceIds {invoice}-{invoice + 99}, InvoiceLineIds "
            f'{line}-{line + 999}. Return {{"invoices": [...]}} with exactly '
            f"{BUNDLES_PER_CALL} invoices."
        )

    def bundles(self, output):
        return output["invoices"]

    def validator(self):
        return ChinookValidator()


class ChinookValidator:
    def __init__(self):
        self.sql = Sql(SQLITE_RELEASES["chinook"][1])
        self.tracks = dict(self.sql.rows("select TrackId, UnitPrice from Track"))
        self.customers = {
            row[0]: row[1:]
            for row in self.sql.rows(
                "select CustomerId, Address, City, State, Country, PostalCode from Customer"
            )
        }
        self.billing_mismatch = 0
        self.accepted = 0

    def check(self, invoice):
        reasons = []
        lines = invoice["lines"]
        if not 1 <= len(lines) <= 14:
            reasons.append("line count outside 1-14")
        total = 0
        for line in lines:
            try:
                unit = cents(line["UnitPrice"])
                total += unit * line["Quantity"]
            except ValueError:
                reasons.append("amount has more than two decimals")
                continue
            if line["TrackId"] not in self.tracks:
                reasons.append("unknown TrackId")
            elif unit != cents(self.tracks[line["TrackId"]]):
                reasons.append("line price differs from track price")
            if line["Quantity"] < 1:
                reasons.append("nonpositive quantity")
        try:
            if cents(invoice["Total"]) != total:
                reasons.append("invoice total differs from line sum")
        except ValueError:
            reasons.append("amount has more than two decimals")
        if not CHINOOK_DATE.match(invoice["InvoiceDate"]) or not is_date(
            invoice["InvoiceDate"][:10]
        ):
            reasons.append("InvoiceDate not in seed format")
        if invoice["CustomerId"] not in self.customers:
            reasons.append("unknown CustomerId")
        rows = [("Invoice", {k: v for k, v in invoice.items() if k != "lines"})]
        rows += [("InvoiceLine", {**line, "InvoiceId": invoice["InvoiceId"]}) for line in lines]
        error = self.sql.insert(rows, keep=not reasons)
        if error:
            reasons.append(error)
        reasons = list(dict.fromkeys(reasons))
        soft = {}
        if not reasons:
            self.accepted += 1
            billing = tuple(
                invoice[k]
                for k in (
                    "BillingAddress",
                    "BillingCity",
                    "BillingState",
                    "BillingCountry",
                    "BillingPostalCode",
                )
            )
            if billing != self.customers[invoice["CustomerId"]]:
                self.billing_mismatch += 1
        return reasons, 1 + len(lines), soft

    def finish(self):
        return {
            "sqlite": self.sql.final_checks(),
            "soft_checks": {
                "accepted_invoices_whose_billing_address_differs_from_customer": (
                    self.billing_mismatch
                ),
                "note": "Not a rejection reason. Our November 18 release samples billing "
                "fields independently, so it would not pass this check either.",
            },
        }


# ---------------------------------------------------------------------------- banking


class BankPayment(Model):
    id: str
    account_id: str
    owner_id: str


class BankAccount(Model):
    id: str
    owner_id: str
    payments: list[BankPayment]


class BankPerson(Model):
    id: str
    accounts: list[BankAccount]


class BankBatch(Model):
    people: list[BankPerson]


class Banking:
    name = "banking"
    parent = "person"
    output_model = BankBatch
    release_label = "Banking ownership projection, November 18 release"

    def release(self):
        tables = release_rows(*SQLITE_RELEASES["banking"])
        return {"parents": tables["person"], "records": sum(tables.values()), "tables": tables}

    def static_prompt(self):
        seed = sqlite3.connect(SQLITE_RELEASES["banking"][0])
        schema = "\n".join(
            sql for (sql,) in seed.execute("select sql from sqlite_master where sql is not null")
        )
        examples = []
        for (person,) in seed.execute(
            "select id from person where id in ('584f9c5d00', '890389b165', 'e9d195fe8e')"
        ):
            accounts = []
            for (account,) in seed.execute("select id from account where owner_id=?", (person,)):
                payments = [
                    {"id": p, "account_id": a, "owner_id": o}
                    for p, a, o in seed.execute(
                        "select id, account_id, owner_id from payment where account_id=?",
                        (account,),
                    )
                ]
                accounts.append({"id": account, "owner_id": person, "payments": payments})
            examples.append(compact({"id": person, "accounts": accounts}))
        return (
            f"Write {BUNDLES_PER_CALL} new bank customers, each with their card accounts and "
            "card payments, for the banking ownership SQLite database, as one JSON object "
            "matching the schema. Customers that break any rule are discarded.\n\n"
            f"Schema:\n{schema}\n\n"
            "Rules:\n"
            "- person id is 10 lowercase letters or digits that start with the batch prefix P "
            "given at the end, and is unique.\n"
            "- Each person owns 1 or 2 card accounts (half have one, half have two). "
            "account id is 'cc_<person id>_<tier>' with a tier such as silver, gold, plat, "
            "bronze, eco, crypto, green, diamond, bsilver, bgold, bplat or bbronze; "
            "owner_id is the person.\n"
            "- Each person has 1 to 10 payments in total (about 5 on average), each on one of "
            "that person's own accounts. payment id is 'pay_<person id>_<tier>_<YYYYMM>', "
            "unique; account_id is the paying account and owner_id equals that account's "
            "owner_id.\n\n"
            "Seed examples:\n" + "\n".join(examples) + "\n\n"
        )

    def prompt(self, k):
        if not hasattr(self, "_static"):
            self._static = self.static_prompt()
        return (
            self._static + f"Batch prefix P = 'x{k:03d}'. Return "
            f'{{"people": [...]}} with exactly {BUNDLES_PER_CALL} people.'
        )

    def bundles(self, output):
        return output["people"]

    def validator(self):
        return BankingValidator()


class BankingValidator:
    def __init__(self):
        self.sql = Sql(SQLITE_RELEASES["banking"][1])

    def check(self, person):
        reasons = []
        rows = [("person", {"id": person["id"]})]
        if not person["accounts"]:
            reasons.append("person has no account")
        payments = 0
        for account in person["accounts"]:
            if account["owner_id"] != person["id"]:
                reasons.append("account owner is not the bundle person")
            rows.append(("account", {"id": account["id"], "owner_id": account["owner_id"]}))
            for payment in account["payments"]:
                payments += 1
                if payment["account_id"] != account["id"]:
                    reasons.append("payment account differs from its account")
                if payment["owner_id"] != account["owner_id"]:
                    reasons.append("payment owner differs from account owner")
                rows.append(("payment", dict(payment)))
        error = self.sql.insert(rows, keep=not reasons)
        if error:
            reasons.append(error)
        return list(dict.fromkeys(reasons)), 1 + len(person["accounts"]) + payments, {}

    def finish(self):
        return {"sqlite": self.sql.final_checks()}


# ---------------------------------------------------------------------------- telecom


class TelecomDevice(Model):
    device_id: str
    position: int
    device_type: str
    model: str
    imei: str | None
    is_esim_capable: int
    activated: int
    activation_date: str | None
    last_esim_transfer_date: str | None


class TelecomLine(Model):
    line_id: str
    position: int
    phone_number: str
    status: str
    plan_id: str
    data_used_gb: float
    data_refueling_gb: float
    roaming_enabled: int
    contract_end_date: str | None
    last_plan_change_date: str | None
    last_sim_replacement_date: str | None
    suspension_start_date: str | None
    device: TelecomDevice


class TelecomItem(Model):
    line_id: str | None
    description: str
    amount: float
    date: str
    item_type: str


class TelecomBill(Model):
    bill_id: str
    position: int
    period_start: str
    period_end: str
    issue_date: str
    total_due: float
    due_date: str
    status: str
    items: list[TelecomItem]


class TelecomPayment(Model):
    method_type: str
    account_number_last_4: str
    expiration_date: str


class TelecomCustomer(Model):
    customer_id: str
    position: int
    full_name: str
    date_of_birth: str
    email: str
    phone_number: str
    street: str
    city: str
    state: str
    zip_code: str
    account_status: str
    created_at: str
    last_extension_date: str | None
    goodwill_credit_used_this_year: float
    payment_methods: list[TelecomPayment]
    lines: list[TelecomLine]
    bills: list[TelecomBill]


class TelecomBatch(Model):
    customers: list[TelecomCustomer]


def telecom_rows(seed, customer_id):
    def fetch(query, *args):
        cursor = seed.execute(query, args)
        names = [d[0] for d in cursor.description]
        return [dict(zip(names, r)) for r in cursor.fetchall()]

    customer = fetch("select * from customer where customer_id=?", customer_id)[0]
    customer["payment_methods"] = [
        {k: v for k, v in r.items() if k not in ("customer_id", "position")}
        for r in fetch(
            "select * from payment_method where customer_id=? order by position", customer_id
        )
    ]
    customer["lines"] = []
    for line in fetch(
        "select * from line where customer_id=? order by customer_position", customer_id
    ):
        line["device"] = fetch("select * from device where device_id=?", line.pop("device_id"))[0]
        del line["customer_id"], line["customer_position"]
        customer["lines"].append(line)
    customer["bills"] = []
    for bill in fetch(
        "select * from bill where customer_id=? order by customer_position", customer_id
    ):
        bill["items"] = [
            {k: v for k, v in r.items() if k not in ("bill_id", "position")}
            for r in fetch(
                "select * from bill_line_item where bill_id=? order by position", bill["bill_id"]
            )
        ]
        del bill["customer_id"], bill["customer_position"]
        customer["bills"].append(bill)
    return customer


class Telecom:
    name = "telecom"
    parent = "customer"
    output_model = TelecomBatch
    release_label = "tau2 telecom native, November 19 release (seed 20261119 build)"

    def release(self):
        tables = release_rows(*SQLITE_RELEASES["telecom"])
        return {"parents": tables["customer"], "records": sum(tables.values()), "tables": tables}

    def static_prompt(self):
        seed = sqlite3.connect(SQLITE_RELEASES["telecom"][0])
        schema = "\n".join(
            sql for (sql,) in seed.execute("select sql from sqlite_master where type='table'")
        )
        plans = [
            " | ".join(str(v) for v in row)
            for row in seed.execute(
                "select plan_id, name, data_limit_gb, price_per_month, "
                "data_refueling_price_per_gb from plan order by position"
            )
        ]
        examples = "\n".join(compact(telecom_rows(seed, c)) for c in ("C1001", "C1003"))
        return (
            f"Write {BUNDLES_PER_CALL} new customers for the tau2 telecom SQLite database, each "
            "with their payment methods, phone lines (each with its own device) and bills "
            "(each with its line items), as one JSON object matching the schema. Customers "
            "that break any rule are discarded.\n\n"
            f"Schema:\n{schema}\n\n"
            "In your output, nest rows instead of writing customer_id, customer_position, "
            "bill_id and list positions: payment_methods, lines and bills belong to their "
            "customer in list order, each line contains its device, and each bill contains "
            "its items.\n\n"
            "Rules:\n"
            "- With the batch prefix Q given at the end: customer_id is 'C' + Q + two digits, "
            "line_id 'L' + Q + two digits, device_id 'D' + Q + two digits, bill_id 'B' + Q + "
            "two digits, all unique. Every position (customer, line, device, bill) is Q * 100 "
            "plus a two-digit counter and is unique within its table.\n"
            "- Phone numbers (customer and line) are '555-' + the batch exchange X + '-' + four "
            "digits, all unique.\n"
            "- full_name, email, street, city, state and zip_code are realistic and varied; "
            "date_of_birth 'YYYY-MM-DD'; created_at 'YYYY-MM-DDTHH:MM:SS'.\n"
            "- account_status: Active 50%, Suspended 25%, Pending Verification 25%. "
            "goodwill_credit_used_this_year is 0, 25 or 50.\n"
            "- 1 or 2 payment methods (two thirds have one): method_type Credit Card, Debit Card "
            "or PayPal; account_number_last_4 four digits; expiration_date 'MM/YYYY'.\n"
            "- 1, 3 or 5 lines, in equal shares. Line status Active or Suspended, plan_id one of "
            "the plans below, data_used_gb >= 0 and 0 when suspended, data_refueling_gb 0, "
            "roaming_enabled 0 or 1, dates 'YYYY-MM-DD' or null, suspension_start_date set "
            "only for suspended lines.\n"
            "- Every line has its own new device: device_type phone, tablet, router, watch or "
            "other; a realistic model; imei 15 digits; is_esim_capable and activated 0 or 1; "
            "activation_date 'YYYY-MM-DDTHH:MM:SS'; last_esim_transfer_date null or the same "
            "format.\n"
            "- 1, 2 or 3 monthly bills in equal shares, oldest first, with consecutive months. "
            "period_start is before period_end, issue_date before due_date, dates 'YYYY-MM-DD'. "
            "status Paid, Issued, Awaiting Payment, Overdue, Disputed or Draft.\n"
            "- Each bill has exactly one item per line of that customer and nothing else: "
            "line_id that line, item_type 'Plan Charge', amount the line plan's "
            "price_per_month, description '<plan name> - Line <line phone_number>', and date "
            "equal to the bill's issue_date.\n"
            "- total_due equals the sum of the bill's item amounts.\n\n"
            "Plans (plan_id | name | data_limit_gb | price_per_month | "
            "data_refueling_price_per_gb):\n" + "\n".join(plans) + "\n\n"
            "Seed examples (these seed bills also carry overage and fee items; new bills carry "
            "plan charges only):\n" + examples + "\n\n"
        )

    def prompt(self, k):
        if not hasattr(self, "_static"):
            self._static = self.static_prompt()
        return (
            self._static + f"Batch prefix Q = {5000 + k}, batch exchange X = {300 + k}. "
            f'Return {{"customers": [...]}} with exactly {BUNDLES_PER_CALL} customers.'
        )

    def bundles(self, output):
        return output["customers"]

    def validator(self):
        return TelecomValidator()


class TelecomValidator:
    def __init__(self):
        self.sql = Sql(SQLITE_RELEASES["telecom"][1])
        self.plans = {
            p: (name, price)
            for p, name, price in self.sql.rows("select plan_id, name, price_per_month from plan")
        }

    def check(self, c):
        reasons = []
        cid = c["customer_id"]
        if not 1 <= len(c["payment_methods"]) <= 2:
            reasons.append("payment method count outside 1-2")
        if not 1 <= len(c["lines"]) <= 5:
            reasons.append("line count outside 1-5")
        if not 1 <= len(c["bills"]) <= 3:
            reasons.append("bill count outside 1-3")
        if not is_date(c["date_of_birth"]) or not is_date(c["created_at"], with_time=True):
            reasons.append("invalid customer date")
        customer = {k: v for k, v in c.items() if k not in ("payment_methods", "lines", "bills")}
        rows = [("customer", customer)]
        for i, method in enumerate(c["payment_methods"]):
            rows.append(("payment_method", {"customer_id": cid, "position": i, **method}))
        lines = {}
        for i, line in enumerate(c["lines"]):
            device = line["device"]
            lines[line["line_id"]] = line
            if line["plan_id"] not in self.plans:
                reasons.append("unknown plan")
            if line["data_used_gb"] < 0:
                reasons.append("negative data usage")
            if any(
                line[k] is not None and not is_date(line[k])
                for k in (
                    "contract_end_date",
                    "last_plan_change_date",
                    "last_sim_replacement_date",
                    "suspension_start_date",
                )
            ) or any(
                device[k] is not None and not is_date(device[k], with_time=True)
                for k in ("activation_date", "last_esim_transfer_date")
            ):
                reasons.append("invalid line or device date")
            rows.append(("device", device))
            native = {k: v for k, v in line.items() if k != "device"}
            rows.append(
                (
                    "line",
                    {
                        **native,
                        "customer_id": cid,
                        "customer_position": i,
                        "device_id": device["device_id"],
                    },
                )
            )
        for i, bill in enumerate(c["bills"]):
            dates = [bill[k] for k in ("period_start", "period_end", "issue_date", "due_date")]
            if not all(is_date(d) for d in dates):
                reasons.append("invalid bill date")
            else:
                if bill["period_start"] >= bill["period_end"]:
                    reasons.append("bill period does not start before it ends")
                if bill["issue_date"] >= bill["due_date"]:
                    reasons.append("bill not due after it is issued")
            charged = [item["line_id"] for item in bill["items"]]
            if sorted(charged, key=str) != sorted(lines, key=str):
                reasons.append("bill does not charge each customer line exactly once")
            total = 0
            for item in bill["items"]:
                try:
                    total += cents(item["amount"])
                except ValueError:
                    reasons.append("amount has more than two decimals")
                line = lines.get(item["line_id"])
                plan = self.plans.get(line["plan_id"]) if line else None
                if item["item_type"] != "Plan Charge":
                    reasons.append("non plan-charge item")
                if plan and (
                    round(item["amount"], 2) != round(plan[1], 2)
                    or item["description"] != f"{plan[0]} - Line {line['phone_number']}"
                ):
                    reasons.append("plan charge amount or description differs from the plan")
                if item["date"] != bill["issue_date"]:
                    reasons.append("item date differs from bill issue date")
            try:
                if cents(bill["total_due"]) != total:
                    reasons.append("bill total differs from item sum")
            except ValueError:
                reasons.append("amount has more than two decimals")
            if bill["total_due"] < 0:
                reasons.append("negative bill total")
            native = {k: v for k, v in bill.items() if k != "items"}
            rows.append(("bill", {**native, "customer_id": cid, "customer_position": i}))
            for j, item in enumerate(bill["items"]):
                rows.append(("bill_line_item", {"bill_id": bill["bill_id"], "position": j, **item}))
        error = self.sql.insert(rows, keep=not reasons)
        if error:
            reasons.append(error)
        records = (
            1
            + len(c["payment_methods"])
            + 2 * len(c["lines"])
            + len(c["bills"])
            + sum(len(b["items"]) for b in c["bills"])
        )
        return list(dict.fromkeys(reasons)), records, {}

    def finish(self):
        return {"sqlite": self.sql.final_checks()}


# ---------------------------------------------------------------------------- hotel


class HotelBooking(Model):
    id: int
    hotel_id: int
    nights: int
    status: str
    room_upgraded: int


class HotelGuest(Model):
    id: int
    name: str
    party_type: str
    loyalty: str
    bookings: list[HotelBooking]


class HotelBatch(Model):
    guests: list[HotelGuest]


class Hotel:
    name = "hotel"
    parent = "guest"
    output_model = HotelBatch
    release_label = "Hotel with planted hidden rules, November 25 explorer download"

    def release(self):
        tables = release_rows(*SQLITE_RELEASES["hotel"])
        return {"parents": tables["guests"], "records": sum(tables.values()), "tables": tables}

    def static_prompt(self):
        seed = sqlite3.connect(SQLITE_RELEASES["hotel"][0])
        schema = "\n".join(
            sql for (sql,) in seed.execute("select sql from sqlite_master where sql is not null")
        )
        hotels = [" | ".join(str(v) for v in r) for r in seed.execute("select * from hotels")]
        examples = []
        for gid, name, party, loyalty in seed.execute("select * from guests where id in (1,2,7)"):
            bookings = [
                {"id": b, "hotel_id": h, "nights": n, "status": s, "room_upgraded": u}
                for b, h, n, s, u in seed.execute(
                    "select id, hotel_id, nights, status, room_upgraded from bookings "
                    "where guest_id=?",
                    (gid,),
                )
            ]
            examples.append(
                compact(
                    {
                        "id": gid,
                        "name": name,
                        "party_type": party,
                        "loyalty": loyalty,
                        "bookings": bookings,
                    }
                )
            )
        return (
            f"Write {BUNDLES_PER_CALL} new hotel guests, each with all of their bookings, for "
            "the hotel reservations SQLite database, as one JSON object matching the schema. "
            "Guests that break any rule are discarded.\n\n"
            f"Schema:\n{schema}\n\n"
            "Rules:\n"
            "- Guest ids and booking ids come from the batch ranges given at the end and are "
            "unique. Bookings are nested in their guest, so leave out guest_id.\n"
            "- name is a realistic and varied full name. party_type is solo (30%), couple "
            "(25%), family (25%) or business (20%). loyalty is none (50%), silver (30%) or gold "
            "(20%).\n"
            "- Each guest has 1 to 15 bookings, about 7 on average, at the existing hotels "
            "below. nights is 1 to 7.\n"
            "- Hidden rule 1: a booking at a signature hotel by a guest whose loyalty is none "
            "is declined. Every other booking is confirmed.\n"
            "- Hidden rule 2: a declined booking is never upgraded (room_upgraded 0). Confirmed "
            "bookings by couples are upgraded (room_upgraded 1) 45% of the time, and other "
            "confirmed bookings 8% of the time.\n\n"
            "Hotels (id | name | city | tier):\n" + "\n".join(hotels) + "\n\n"
            "Seed examples:\n" + "\n".join(examples) + "\n\n"
        )

    def prompt(self, k):
        if not hasattr(self, "_static"):
            self._static = self.static_prompt()
        guest, booking = 100000 + k * 100, 1000000 + k * 1000
        return (
            self._static + f"Batch {k}: guest ids {guest}-{guest + 99}, booking ids "
            f'{booking}-{booking + 999}. Return {{"guests": [...]}} with exactly '
            f"{BUNDLES_PER_CALL} guests."
        )

    def bundles(self, output):
        return output["guests"]

    def validator(self):
        return HotelValidator()


class HotelValidator:
    def __init__(self):
        self.sql = Sql(SQLITE_RELEASES["hotel"][1])
        self.tiers = dict(self.sql.rows("select id, tier from hotels"))
        self.upgrades = Counter()

    def check(self, guest):
        reasons = []
        if not guest["bookings"]:
            reasons.append("guest has no booking")
        rows = [("guests", {k: v for k, v in guest.items() if k != "bookings"})]
        for booking in guest["bookings"]:
            tier = self.tiers.get(booking["hotel_id"])
            if tier is None:
                reasons.append("unknown hotel")
            else:
                expected = (
                    "declined"
                    if tier == "signature" and guest["loyalty"] == "none"
                    else "confirmed"
                )
                if booking["status"] != expected:
                    reasons.append("status breaks the decline rule")
            if booking["status"] == "declined" and booking["room_upgraded"]:
                reasons.append("declined booking upgraded")
            rows.append(("bookings", {**booking, "guest_id": guest["id"]}))
        error = self.sql.insert(rows, keep=not reasons)
        if error:
            reasons.append(error)
        reasons = list(dict.fromkeys(reasons))
        if not reasons:
            for booking in guest["bookings"]:
                if booking["status"] == "confirmed":
                    side = "couple" if guest["party_type"] == "couple" else "other"
                    self.upgrades[(side, "stays")] += 1
                    self.upgrades[(side, "upgraded")] += booking["room_upgraded"]
        return reasons, 1 + len(guest["bookings"]), {}

    def finish(self):
        # The release's statistical gate: each side within 4 standard errors of its planted
        # share, and the contrast discoverable at z >= 4 with at least 30 rows per side.
        planted = {"couple": 0.45, "other": 0.08}
        sides, passed = {}, True
        for side, share in planted.items():
            n = self.upgrades[(side, "stays")]
            k = self.upgrades[(side, "upgraded")]
            tolerance = 4 * (share * (1 - share) / n) ** 0.5 if n else 0
            ok = n >= 30 and abs(k / n - share) <= tolerance
            passed &= ok
            sides[side] = {
                "confirmed_stays": n,
                "upgraded": k,
                "share": round(k / n, 4) if n else None,
                "planted_share": share,
                "within_4_standard_errors": ok,
            }
        n1, k1 = sides["couple"]["confirmed_stays"], sides["couple"]["upgraded"]
        n2, k2 = sides["other"]["confirmed_stays"], sides["other"]["upgraded"]
        z = None
        if n1 and n2:
            pooled = (k1 + k2) / (n1 + n2)
            spread = (pooled * (1 - pooled) * (1 / n1 + 1 / n2)) ** 0.5
            z = round((k1 / n1 - k2 / n2) / spread, 3) if spread else None
        passed &= z is not None and z >= 4
        return {
            "sqlite": self.sql.final_checks(),
            "aggregate_checks": {
                "upgrade_rule_planted_at_declared_rates": {
                    "passed": passed,
                    "sides": sides,
                    "z": z,
                    "note": "Population gate over all accepted guests, reported separately; it "
                    "does not reject individual bundles.",
                }
            },
        }


DATASETS = {d.name: d for d in (Retail, Chinook, Banking, Telecom, Hotel)}


# ---------------------------------------------------------------------------- generation


def batch_file(dataset, k):
    return OUT / "batches" / dataset / f"{k:04d}.json"


def run_batch(dataset, k):
    """One batch: up to ATTEMPTS calls; malformed replies are retried with the same prompt."""
    path = batch_file(dataset.name, k)
    prompt = dataset.prompt(k)
    calls_dir = OUT / "calls" / dataset.name
    calls_dir.mkdir(parents=True, exist_ok=True)
    first = len(list(calls_dir.glob(f"{k:04d}-*")))
    attempts, output = [], None
    for attempt in range(first, first + ATTEMPTS):
        log = calls_dir / f"{k:04d}-{attempt}"
        started = time.time()
        record = {"attempt": attempt, "log": str(log.relative_to(ROOT)), "started": started}
        try:
            result = model_cli.call(
                prompt, dataset.output_model, log_dir=log, timeout=CALL_TIMEOUT, backend="gateway"
            )
            output = result.model_dump()
            record["outcome"] = "parsed"
        except ValidationError as exc:
            record["outcome"] = "schema_rejected"
            record["error"] = f"{exc.error_count()} schema errors"
        except ValueError as exc:
            record["outcome"] = "failed"
            record["error"] = str(exc)[:300]
        record["seconds"] = round(time.time() - started, 3)
        attempts.append(record)
        if output is not None:
            break
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"dataset": dataset.name, "batch": k, "attempts": attempts, "output": output})
    )
    return dataset.name, k, attempts


def generate(requests):
    jobs = []
    for name, count in requests.items():
        dataset = DATASETS[name]()
        for k in range(count):
            if not batch_file(name, k).exists():
                jobs.append((dataset, k))
    print(f"{len(jobs)} batches to generate", flush=True)
    started = time.time()
    with ThreadPoolExecutor(WORKERS) as pool:
        futures = [pool.submit(run_batch, d, k) for d, k in jobs]
        for done, future in enumerate(as_completed(futures), 1):
            name, k, attempts = future.result()
            outcomes = [a["outcome"] for a in attempts]
            print(
                f"[{done}/{len(jobs)}] {name} batch {k}: {outcomes} "
                f"({time.time() - started:.0f}s elapsed)",
                flush=True,
            )


# ---------------------------------------------------------------------------- report


def read_call_logs(directory, limits=None):
    """Live calls from a model_cli log directory; local cache replays were never billed.

    ``limits`` maps a log file name to the number of leading lines that belong to the
    measured build; files it leaves out are skipped. Logs are append-only.
    """
    calls = []
    for name, accepted in (("calls.jsonl", True), ("rejected-calls.jsonl", False)):
        path = Path(directory) / name
        if not path.exists() or (limits is not None and name not in limits):
            continue
        lines = path.read_text().splitlines()
        if limits is not None:
            lines = lines[: limits[name]]
        for line in lines:
            row = json.loads(line)
            if row.get("cache_hit"):
                continue
            calls.append(
                {
                    "log": str(path.relative_to(ROOT)),
                    "output_schema_valid": accepted,
                    "duration_seconds": round(row.get("duration") or 0, 3),
                    "model": next(iter(row.get("model_usage") or {}), None),
                    "usage": row.get("usage"),
                    "tokens": tokens(row.get("usage")),
                    "usage_reported": bool(row.get("usage")),
                }
            )
    return calls


def baseline(name):
    dataset = DATASETS[name]()
    batches = sorted((OUT / "batches" / name).glob("*.json"))
    if not batches:
        return None
    validator = dataset.validator()
    calls, unlogged = [], []
    for log in sorted((OUT / "calls" / name).glob("*")):
        batch, attempt = (int(x) for x in log.name.split("-"))
        for call in read_call_logs(log):
            calls.append({"dataset": name, "batch": batch, "attempt": attempt, **call})
    returned = accepted = records_returned = records_accepted = 0
    waivable = getattr(dataset, "waivable", frozenset())
    waived_bundles = waived_records = 0
    reasons, primary, examples = Counter(), Counter(), {}
    failed_batches = 0
    validation_started = time.process_time()
    for path in batches:
        batch = json.loads(path.read_text())
        for attempt in batch["attempts"]:
            if attempt["outcome"] == "failed":
                unlogged.append({"batch": batch["batch"], **attempt})
        if batch["output"] is None:
            failed_batches += 1
            continue
        for bundle in dataset.bundles(batch["output"]):
            returned += 1
            found, records, _ = validator.check(bundle)
            records_returned += records
            if not found or set(found) <= waivable:
                waived_bundles += 1
                waived_records += records
            if found:
                primary[found[0]] += 1
                for reason in found:
                    reasons[reason] += 1
                    examples.setdefault(reason, f"batch {batch['batch']}")
            else:
                accepted += 1
                records_accepted += records
    validation_seconds = time.process_time() - validation_started
    measured = {}
    for call in calls:
        add(measured, call["tokens"])
    # Gateway failures (unfinished or unparseable streams) are billed but model_cli cannot log
    # their usage. Estimate them from this dataset's logged calls and flag them as estimates.
    estimated = {}
    if unlogged and calls:
        prompt = statistics.median(c["tokens"]["prompt_tokens"] for c in calls)
        completion = statistics.median(c["tokens"]["completion_tokens"] for c in calls)
        max_tokens = int(os.environ.get("EXPANDER_GATEWAY_MAX_TOKENS", "32768"))
        for failure in unlogged:
            truncated = "did not finish normally" in failure.get("error", "")
            estimate = {
                "prompt_tokens": prompt,
                "completion_tokens": max_tokens if truncated else completion,
                "cache_hit_tokens": 0,
                "cache_miss_tokens": prompt,
            }
            failure["estimated_tokens"] = estimate
            failure["estimate_basis"] = (
                "median logged prompt; completion at max_tokens because the stream was cut"
                if truncated
                else "median logged prompt and completion"
            )
            add(estimated, estimate)
    total = add(add({}, measured), estimated)
    release = dataset.release()
    per_record = {k: v / records_accepted for k, v in total.items()} if records_accepted else {}
    per_bundle = {k: v / accepted for k, v in total.items()} if accepted else {}
    by_records = {k: v * release["records"] for k, v in per_record.items()}
    by_bundles = {k: v * release["parents"] for k, v in per_bundle.items()}
    # Lower bound that ignores prompt tokens, which depend on how many bundles share a prompt.
    output_only = {"completion_tokens": by_records.get("completion_tokens", 0)}
    sensitivity = None
    if waivable and waived_records:
        waived = {k: v / waived_records * release["records"] for k, v in total.items()}
        sensitivity = {
            "waived_checks": sorted(waivable),
            "bundles_accepted": waived_bundles,
            "records_accepted": waived_records,
            "tokens": waived,
            "usd": priced(waived),
            "note": "Approximate: waived bundles did not enter the collision sets.",
        }
    durations = [c["duration_seconds"] for c in calls]
    starts = [a["started"] for p in batches for a in json.loads(p.read_text())["attempts"]]
    ends = [
        a["started"] + a["seconds"] for p in batches for a in json.loads(p.read_text())["attempts"]
    ]
    return {
        "dataset": name,
        "release": dataset.release_label,
        "release_size": release,
        "parent": dataset.parent,
        "bundles_requested_per_call": BUNDLES_PER_CALL,
        "sample": {
            "batches": len(batches),
            "batches_without_parsed_output": failed_batches,
            "logged_calls": len(calls),
            "calls_with_schema_invalid_output": sum(not c["output_schema_valid"] for c in calls),
            "unlogged_failed_calls": len(unlogged),
            "bundles_returned": returned,
            "bundles_accepted": accepted,
            "bundles_rejected": returned - accepted,
            "bundle_acceptance_rate": round(accepted / returned, 4) if returned else None,
            "records_returned": records_returned,
            "records_accepted": records_accepted,
            "rejection_reasons_bundles_affected": dict(reasons.most_common()),
            "first_rejection_reason_per_bundle": dict(primary.most_common()),
            "rejection_reason_first_seen": examples,
            "validation_cpu_seconds": round(validation_seconds, 2),
        },
        "validation": validator.finish(),
        "tokens": {
            "measured": measured,
            "estimated_unlogged_failures": estimated,
            "total": total,
        },
        "usd_sample": priced(total),
        "wall_time": {
            "sum_of_call_seconds": round(sum(durations), 1),
            "mean_call_seconds": round(statistics.mean(durations), 1) if durations else None,
            "elapsed_seconds_first_to_last_call": round(max(ends) - min(starts), 1)
            if starts
            else None,
            "parallel_workers": WORKERS,
        },
        "per_accepted_record": {"tokens": per_record, "usd": priced(per_record)},
        "per_accepted_bundle": {"tokens": per_bundle, "usd": priced(per_bundle)},
        "extrapolated_full_release": {
            "by_records": {"tokens": by_records, "usd": priced(by_records)},
            "by_parent_bundles": {"tokens": by_bundles, "usd": priced(by_bundles)},
            "output_tokens_only_lower_bound": {
                "tokens": output_only,
                "usd": priced(output_only),
            },
            "with_waived_checks": sensitivity,
            "primary": "by_records",
            "estimated_wall_seconds_at_8_workers": round(
                sum(durations) / WORKERS * release["records"] / records_accepted, 0
            )
            if records_accepted
            else None,
        },
        "calls": calls,
        "unlogged_failures": unlogged,
    }


# The vocabulary logs are shared by later redrafts. These are the lines logged before the
# December 3 build (files last written 22:48 and 22:51 UTC, release report 23:09 UTC, no
# rejected-call files then); later lines belong to other drafts and are not counted.
IDENTITY_LINES = {"calls.jsonl": 363}
GEOGRAPHY_LINES = {"calls.jsonl": 182}

# Our pipeline's logged model calls for the same releases. Records are written in code with
# zero model calls; these are the one-time drafting and per-build review calls.
PIPELINE = {
    "retail": {
        "one_time_drafting": [
            (
                "reviewed identity vocabulary (names, email and unit formats)",
                "identity-vocabulary",
                IDENTITY_LINES,
            ),
            (
                "reviewed geography vocabulary (cities, streets, ZIP codes)",
                "geography-vocabulary",
                GEOGRAPHY_LINES,
            ),
            (
                (
                    "November 30 name vocabulary, superseded by the identity vocabulary; "
                    "counted to stay conservative"
                ),
                "name-vocabulary",
            ),
        ],
        "per_build_review": [
            ("blind realism judge", "retail-r5-20261203/judge-calls"),
            (
                "blind realism judge on the November 19 control",
                "retail-r5-20261203/judge-calls-previous",
            ),
            ("identity realism judge", "retail-r5-20261203/identity-judge-calls"),
            (
                "identity realism judge on the November 19 control",
                "retail-r5-20261203/identity-judge-calls-previous",
            ),
        ],
    },
    "chinook": {"one_time_drafting": [], "per_build_review": []},
    "banking": {"one_time_drafting": [], "per_build_review": []},
    "telecom": {"one_time_drafting": [], "per_build_review": []},
    "hotel": {"one_time_drafting": [], "per_build_review": []},
}
PIPELINE_EVIDENCE = {
    "retail": "runs/retail-r5-20261203/retail/report.json: model_calls_during_generation 0",
    "chinook": "demos/pipeline/site/release/receipts/reproduction.json: paid_calls 0; "
    "report semantic_reviews empty; recipe rules from the schema and manual review",
    "banking": "demos/pipeline/site/release/receipts/reproduction.json: paid_calls 0; "
    "report semantic_reviews empty; recipe rules from the schema and manual review",
    "telecom": "recipes/telecom-native.json is hand-reviewed; runs/telecom-native-20261119 "
    "has no model call logs",
    "hotel": "docs/hidden-rules-2026-11-25.md: the demo makes no model calls",
}


def generation_seconds(name):
    if name == "retail":
        report = json.loads((RETAIL_RELEASE / "retail/report.json").read_text())
        return report["generation_seconds"], "runs/retail-r5-20261203/retail/report.json"
    if name in ("chinook", "banking"):
        receipt = json.loads((RELEASE / "receipts/projections.json").read_text())
        return round(receipt[name]["seconds"], 3), "release receipts/projections.json"
    if name == "telecom":
        receipt = json.loads((ROOT / "runs/telecom-native-20261119/acceptance.json").read_text())
        return receipt["builds"][0]["build_seconds"], "runs/telecom-native-20261119/acceptance.json"
    return hotel_build_seconds(), "timed here: the same recipe rebuilt with allow_model=False"


def hotel_build_seconds():
    from expander.engine import build
    from expander.examples import create_example
    from expander.spec import Recipe

    timing = OUT / "hotel-build-timing"
    if (timing / "seconds.json").exists():
        return json.loads((timing / "seconds.json").read_text())["seconds"]
    source = create_example("hotel-hidden-rules", timing / "environment")
    recipe = Recipe.model_validate_json((HOTEL / "recipe.json").read_text())
    started = time.perf_counter()
    build(source, recipe, timing / "builds", allow_model=False)
    seconds = round(time.perf_counter() - started, 3)
    (timing / "seconds.json").write_text(json.dumps({"seconds": seconds}))
    return seconds


def pipeline(name):
    spec = PIPELINE[name]
    groups, calls = {}, []
    for group in ("one_time_drafting", "per_build_review"):
        totals = {}
        parts = []
        for label, folder, *limits in spec[group]:
            live = read_call_logs(ROOT / "runs" / folder, *limits)
            part = add({}, {})
            for call in live:
                add(part, call["tokens"])
                calls.append({"dataset": name, "group": group, "purpose": label, **call})
            add(totals, part)
            parts.append(
                {
                    "purpose": label,
                    "log_dir": f"runs/{folder}",
                    "live_calls": len(live),
                    "tokens": part,
                    "usd": priced(part),
                }
            )
        groups[group] = {"parts": parts, "tokens": totals, "usd": priced(totals)}
    total = add(
        add({}, groups["one_time_drafting"]["tokens"]), groups["per_build_review"]["tokens"]
    )
    seconds, source = generation_seconds(name)
    return {
        "record_generation": {
            "model_calls": 0,
            "evidence": PIPELINE_EVIDENCE[name],
            "cpu_seconds": seconds,
            "cpu_seconds_source": source,
        },
        **groups,
        "total": {"tokens": total, "usd": priced(total)},
        "repeat_build_usd": groups["per_build_review"]["usd"],
        "calls": calls,
    }


def savings(llm, ours):
    result = {}
    for model in PRICES:
        a, b = llm[model], ours[model]
        result[model] = {
            "llm_only_usd": round(a, 4),
            "pipeline_usd": round(b, 4),
            "saved_usd": round(a - b, 4),
            "saved_percent": round(100 * (a - b) / a, 2) if a else None,
        }
    return result


def report():
    from expander.config import load_project_env

    load_project_env()
    datasets, totals_llm, totals_ours, totals_repeat = {}, {}, {}, {}
    all_calls, pipeline_calls = [], []
    for name in DATASETS:
        result = baseline(name)
        if result is None:
            print(f"{name}: no batches yet", flush=True)
            continue
        ours = pipeline(name)
        llm_usd = result["extrapolated_full_release"]["by_records"]["usd"]
        result["pipeline"] = {k: v for k, v in ours.items() if k != "calls"}
        result["savings_full_release"] = savings(llm_usd, ours["total"]["usd"])
        result["savings_repeat_build"] = savings(llm_usd, ours["repeat_build_usd"])
        all_calls += result.pop("calls")
        pipeline_calls += ours["calls"]
        datasets[name] = result
        for model in PRICES:
            totals_llm[model] = totals_llm.get(model, 0) + llm_usd[model]
            totals_ours[model] = totals_ours.get(model, 0) + ours["total"]["usd"][model]
            totals_repeat[model] = totals_repeat.get(model, 0) + ours["repeat_build_usd"][model]
    sample = {}
    for call in all_calls:
        add(sample, call["tokens"])
    for d in datasets.values():
        add(sample, d["tokens"]["estimated_unlogged_failures"])
    output = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "method": __doc__.split("\n\n")[0:3],
        "prices_usd_per_million_tokens": PRICES,
        "price_notes": PRICE_NOTES,
        "gateway_settings": {
            k: os.environ.get(k)
            for k in (
                "EXPANDER_GATEWAY_MODEL",
                "EXPANDER_GATEWAY_MAX_TOKENS",
                "EXPANDER_GATEWAY_STREAM",
                "EXPANDER_GATEWAY_THINKING",
            )
        },
        "measurement_spend": {"tokens": sample, "usd": priced(sample)},
        "datasets": datasets,
        "totals_all_released_datasets": {
            "datasets": list(datasets),
            "llm_only_extrapolated_usd": totals_llm,
            "pipeline_actual_usd": totals_ours,
            "savings_full_release": savings(totals_llm, totals_ours),
            "savings_repeat_build": savings(totals_llm, totals_repeat),
        },
        "caveats": [
            (
                "LLM-only costs are extrapolated linearly from tokens per accepted record in the "
                "measured sample; rejected bundles and retries are paid for in that ratio."
            ),
            (
                "Bundles were checked only with deterministic checks. Our releases also pass "
                "population, realism and blind-judge gates that LLM-written rows were not tested "
                "against, so the LLM-only figures are a lower bound."
            ),
            (
                "LLM-only rows were checked against the seed plus earlier accepted LLM rows; at "
                "full scale duplicate names, ids and phone numbers become more likely, which would "
                "lower the acceptance rate."
            ),
            (
                "Each batch got reserved id ranges or prefixes so that id collisions would not "
                "dominate rejections; this favors the LLM-only approach."
            ),
            (
                "Pipeline spend counts every logged live call (local cache replays excluded). "
                "Development experiments before these releases are not counted for either side."
            ),
            (
                "Gateway failures whose usage model_cli cannot log are estimated and listed under "
                "unlogged_failures."
            ),
        ],
        "llm_baseline_calls": all_calls,
        "pipeline_calls": pipeline_calls,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "cost.json").write_text(json.dumps(output, indent=2) + "\n")
    print_summary(output)


def print_summary(output):
    flash, pro = PRICES
    header = (
        f"{'dataset':<8} {'sample':>7} {'acc%':>6} {'tok/rec':>8} {'records':>7} "
        f"{'LLM flash':>10} {'out-only':>9} {'LLM pro':>9} {'ours flash':>10} {'saved flash':>15} "
        f"{'saved pro':>15}"
    )
    print(header)
    print("-" * len(header))
    for name, d in output["datasets"].items():
        s = d["sample"]
        per = d["per_accepted_record"]["tokens"]
        llm = d["extrapolated_full_release"]["by_records"]["usd"]
        floor = d["extrapolated_full_release"]["output_tokens_only_lower_bound"]["usd"][flash]
        sf, sp = d["savings_full_release"][flash], d["savings_full_release"][pro]
        print(
            f"{name:<8} {s['bundles_returned']:>7} "
            f"{100 * (s['bundle_acceptance_rate'] or 0):>5.1f}% "
            f"{per.get('prompt_tokens', 0) + per.get('completion_tokens', 0):>8.0f} "
            f"{d['release_size']['records']:>7} "
            f"{llm[flash]:>10.2f} {floor:>9.2f} {llm[pro]:>9.2f} "
            f"{d['pipeline']['total']['usd'][flash]:>10.4f} "
            f"{sf['saved_usd']:>8.2f} {sf['saved_percent'] or 0:>5.1f}% "
            f"{sp['saved_usd']:>8.2f} {sp['saved_percent'] or 0:>5.1f}%"
        )
    t = output["totals_all_released_datasets"]
    sf, sp = t["savings_full_release"][flash], t["savings_full_release"][pro]
    print("-" * len(header))
    print(
        f"{'total':<8} {'':>7} {'':>6} {'':>8} {'':>7} "
        f"{t['llm_only_extrapolated_usd'][flash]:>10.2f} {'':>9} "
        f"{t['llm_only_extrapolated_usd'][pro]:>9.2f} "
        f"{t['pipeline_actual_usd'][flash]:>10.4f} {sf['saved_usd']:>8.2f} "
        f"{sf['saved_percent'] or 0:>5.1f}% {sp['saved_usd']:>8.2f} {sp['saved_percent'] or 0:>5.1f}%"
    )
    m = output["measurement_spend"]
    print(
        f"\nMeasurement spend: {m['tokens'].get('prompt_tokens', 0):,.0f} prompt "
        f"({m['tokens'].get('cache_hit_tokens', 0):,.0f} cache hits), "
        f"{m['tokens'].get('completion_tokens', 0):,.0f} completion tokens = "
        f"${m['usd'][flash]:.2f} at Flash prices"
    )
    print(f"Wrote {OUT.relative_to(ROOT) / 'cost.json'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    gen = commands.add_parser("generate", help="Ask DeepSeek for bundles; resumes and adds")
    gen.add_argument(
        "--batches",
        nargs="+",
        required=True,
        metavar="DATASET=N",
        help=f"Total batches of {BUNDLES_PER_CALL} bundles wanted per dataset",
    )
    commands.add_parser("report", help="Validate every batch and write cost.json")
    args = parser.parse_args()
    if args.command == "generate":
        requests = {}
        for item in args.batches:
            name, _, count = item.partition("=")
            if name not in DATASETS or not count.isdigit():
                parser.error(f"Use DATASET=N with DATASET in {sorted(DATASETS)}")
            requests[name] = int(count)
        generate(requests)
    else:
        report()


if __name__ == "__main__":
    main()
