import random
import sqlite3

import pytest

from expander.database import connect, inspect
from expander.engine import build
from expander.recipe import starter
from expander.seed_profile import key_scheme
from expander.spec import Generator

CITIES = [("Austin", "TX", "78701"), ("Denver", "CO", "80202"), ("Chicago", "IL", "60601")]


def seed(path, customers=30, invoices=60, null_state_every=3):
    """A small shop: customers with US addresses and invoices that copy the address."""
    rng = random.Random(7)
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE customer(
                id TEXT PRIMARY KEY, first_name TEXT NOT NULL, last_name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE, phone TEXT, address TEXT, city TEXT, state TEXT,
                zip TEXT, country TEXT, created_at TEXT NOT NULL);
            CREATE TABLE invoice(
                id INTEGER PRIMARY KEY, customer_id TEXT NOT NULL REFERENCES customer(id),
                invoice_date TEXT NOT NULL, billing_city TEXT, billing_state TEXT,
                note TEXT, total REAL NOT NULL);
        """)
        for i in range(customers):
            city, state, zip_code = CITIES[i % 3]
            db.execute(
                "INSERT INTO customer VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    f"C{1001 + i}",
                    f"First{i}",
                    f"Last{i}",
                    f"first{i}@example.com",
                    f"(512) 555-{1000 + i}",
                    f"{100 + i} Main Street",
                    city,
                    None if i % null_state_every == 0 else state,
                    zip_code,
                    "USA",
                    f"2024-{1 + i % 12:02d}-{1 + i % 27:02d}T09:{i % 60:02d}:00",
                ),
            )
        rows = db.execute("SELECT id, city, state, created_at FROM customer").fetchall()
        for i in range(invoices):
            cid, city, state = rows[i % customers][:3]
            day = f"2025-{1 + (i // 5) % 12:02d}-{1 + (i * 5) % 28:02d} 00:00:00"
            note = None if i % 4 == 0 else ("gift", "rush", "fragile")[i % 3]
            db.execute(
                "INSERT INTO invoice VALUES (?,?,?,?,?,?,?)",
                (i + 1, cid, day, city, state, note, round(rng.uniform(1, 50), 2)),
            )


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    seed(root / "seed.sqlite")
    return root


def grown(source, customers=200, invoices=600):
    recipe = starter(inspect(source / "seed.sqlite"))
    for entity in recipe.entities:
        entity.target_count += customers if entity.table == "customer" else invoices
    return recipe


def test_key_schemes_continue_the_seed():
    assert key_scheme(["C1001", "C1002"]) == {"prefix": "C", "width": 0}
    assert key_scheme(["0012", "0450"]) == {"prefix": "", "width": 4}
    codes = ["a1b2c3", "1a2b3c", "ab12cd", "9z8y7x", "q0w9e8"]
    assert key_scheme(codes) == {"pattern": "%%%%%%"}
    # Too few codes to tell which characters vary.
    assert key_scheme(["Workshop A", "Workshop B"]) is None


def test_starter_measures_keys_lookups_dates_and_people(source):
    recipe = grown(source)
    customer = next(e for e in recipe.entities if e.table == "customer").generators
    invoice = next(e for e in recipe.entities if e.table == "invoice").generators
    assert customer["id"].kind == "sequence" and customer["id"].prefix == "C"
    assert {f: g.role for f, g in customer.items() if g.kind == "person"} == {
        "first_name": "first_name",
        "last_name": "last_name",
        "email": "email",
        "phone": "phone",
        "address": "street_address",
        "city": "city",
        "state": "state",
        "zip": "zip",
        "country": "country",
    }
    assert customer["created_at"].jitter_days > 0
    assert invoice["billing_city"].kind == "lookup"
    assert invoice["billing_city"].via == ["customer_id"]
    assert invoice["billing_city"].target_field == "city"
    assert invoice["invoice_date"].jitter_days > 0


def test_build_gives_real_people_continued_keys_and_seed_like_rows(source, tmp_path):
    result = build(source, grown(source), tmp_path / "out", allow_model=False)
    assert result["report"]["realism"]["passed"]
    with connect(tmp_path / "out" / result["id"] / "clean.sqlite", True) as db:
        ids = [r[0] for r in db.execute("SELECT id FROM customer ORDER BY rowid")]
        assert ids[30:] == [f"C{1031 + i}" for i in range(200)]
        new = [dict(r) for r in db.execute("SELECT * FROM customer WHERE rowid > 30")]
        assert len({(c["first_name"], c["last_name"]) for c in new}) == 200
        assert not any("example.com" in c["email"] for c in new)
        assert all(c["country"] == "USA" and len(c["zip"]) == 5 for c in new)
        # The seed's phone layout, with a real-looking exchange.
        assert all(c["phone"][0] == "(" and c["phone"][4:6] == ") " for c in new)
        assert not any(c["phone"][6:9] == "555" for c in new)
        # Billing fields copy the customer, nulls included.
        assert not db.execute(
            "SELECT count(*) FROM invoice i JOIN customer c ON c.id = i.customer_id "
            "WHERE i.billing_city IS NOT c.city OR i.billing_state IS NOT c.state"
        ).fetchone()[0]
        notes = [r[0] for r in db.execute("SELECT note FROM invoice WHERE id > 60")]
        assert 0.1 < notes.count(None) / len(notes) < 0.4
        states = [r[0] for r in db.execute("SELECT state FROM customer WHERE rowid > 30")]
        assert 0.2 < states.count(None) / len(states) < 0.5
        totals = [r[0] for r in db.execute("SELECT total FROM invoice WHERE id > 60")]
        seed_totals = {r[0] for r in db.execute("SELECT total FROM invoice WHERE id <= 60")}
        assert sum(t in seed_totals for t in totals) < 0.1 * len(totals)
        assert all(1 <= t <= 50 and round(t, 2) == t for t in totals)
        seed_dates = {r[0] for r in db.execute("SELECT invoice_date FROM invoice WHERE id <= 60")}
        new_dates = [r[0] for r in db.execute("SELECT invoice_date FROM invoice WHERE id > 60")]
        assert sum(d in seed_dates for d in new_dates) < 0.5 * len(new_dates)
        assert all(d.endswith(" 00:00:00") for d in new_dates)


def test_realism_audit_fails_placeholder_keys_and_copied_values(source, tmp_path):
    recipe = grown(source)
    customer = next(e for e in recipe.entities if e.table == "customer")
    customer.generators["id"] = Generator(kind="sequence", prefix="expanded-id-")
    with pytest.raises(ValueError, match=r"customer\.key_format:id"):
        build(source, recipe, tmp_path / "out", allow_model=False)


def test_realism_audit_fails_dropped_nulls_and_reused_dates(source, tmp_path):
    recipe = grown(source)
    invoice = next(e for e in recipe.entities if e.table == "invoice")
    invoice.generators["note"] = Generator(kind="pattern", pattern="note ###")
    invoice.generators["invoice_date"] = Generator()
    invoice.generators["total"] = Generator()
    with pytest.raises(ValueError, match=r"invoice\.null_rate:note") as failure:
        build(source, recipe, tmp_path / "out", allow_model=False)
    assert "invoice.seed_value_reuse:invoice_date" in str(failure.value)
    assert "invoice.seed_value_reuse:total" in str(failure.value)


def test_realism_audit_fails_values_the_seed_never_shows(source, tmp_path):
    recipe = grown(source)
    invoice = next(e for e in recipe.entities if e.table == "invoice")
    # Seed totals run 1 to 50; a total in the thousands is a value shape the seed never shows.
    invoice.generators["total"] = Generator(kind="number", min=1000, max=4000)
    with pytest.raises(ValueError, match=r"invoice\.novel_values:total"):
        build(source, recipe, tmp_path / "out", allow_model=False)


def test_jittered_dates_keep_the_seed_order_against_the_parent(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    with sqlite3.connect(root / "seed.sqlite") as db:
        db.executescript("""
            CREATE TABLE account(id INTEGER PRIMARY KEY, opened TEXT NOT NULL);
            CREATE TABLE bill(id INTEGER PRIMARY KEY,
                account_id INTEGER NOT NULL REFERENCES account(id),
                period_start TEXT NOT NULL, period_end TEXT NOT NULL);
        """)
        for i in range(1, 21):
            db.execute("INSERT INTO account VALUES (?, ?)", (i, f"2024-01-{i:02d}"))
            db.execute(
                "INSERT INTO bill VALUES (?,?,?,?)",
                (i, i, f"2024-02-{i:02d}", f"2024-03-{i:02d}"),
            )
    schema = inspect(root / "seed.sqlite")
    bill = next(t for t in schema["tables"] if t["name"] == "bill")
    orders = {(o["field"], o["after"], tuple(o["via"])) for o in bill["profile"]["temporal_orders"]}
    assert ("period_end", "period_start", ()) in orders
    assert ("period_start", "opened", ("account_id",)) in orders
    recipe = starter(schema)
    entity = next(e for e in recipe.entities if e.table == "bill")
    entity.target_count += 300
    result = build(root, recipe, tmp_path / "out", allow_model=False)
    with connect(tmp_path / "out" / result["id"] / "clean.sqlite", True) as db:
        assert not db.execute(
            "SELECT count(*) FROM bill b JOIN account a ON a.id = b.account_id "
            "WHERE b.period_start < a.opened OR b.period_end < b.period_start"
        ).fetchone()[0]
        assert db.execute("SELECT count(DISTINCT period_start) FROM bill").fetchone()[0] >= 18
