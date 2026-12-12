import json
import sqlite3
from pathlib import Path
from typing import Literal, TypedDict

import pytest

from expander.engine import build
from expander.examples import create_example
from expander.spec import Generator, Recipe
from expander.toolkit.chinook import ChinookEnvironment
from expander.toolkit.hotel import HotelEnvironment
from expander.toolkit.northwind import NorthwindEnvironment
from expander.toolkit.package import outcomes_from_recipe, package, tool_planting
from expander.toolkit.runtime import Environment, ToolError, tool

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "runs/dataset-audit-IMGuNesM"


class Item(TypedDict):
    sku: str
    quantity: int


class Toy(Environment):
    name = "toy"

    @tool
    def read(self, key: int, mode: Literal["a", "b"] | None = None):
        """Read one value.

        Args:
            key: The key.
            mode: An optional mode.
        """
        return self.require("SELECT * FROM t WHERE k = ?", (key,), "Row")

    @tool(write=True)
    def write_then_fail(self, items: list[Item]):
        """Write rows, then refuse.

        Args:
            items: Rows to write.
        """
        for item in items:
            self.db.execute("INSERT INTO t VALUES (?, ?)", (item["quantity"], item["sku"]))
        raise ToolError("refused", "No")


@pytest.fixture
def toy(tmp_path):
    path = tmp_path / "toy.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE t (k INTEGER PRIMARY KEY, v TEXT)")
        db.execute("INSERT INTO t VALUES (1, 'one')")
    return path


def test_schemas_follow_signatures_and_docstrings():
    read, write = (s["function"] for s in Toy.tool_schemas())
    assert read["name"] == "read" and read["description"] == "Read one value."
    assert read["parameters"]["required"] == ["key"]
    assert read["parameters"]["properties"]["mode"] == {
        "type": "string",
        "enum": ["a", "b"],
        "description": "An optional mode.",
    }
    item = write["parameters"]["properties"]["items"]["items"]
    assert item["required"] == ["quantity", "sku"] and not item["additionalProperties"]


def test_calls_are_checked_and_failed_writes_roll_back(toy):
    before = toy.read_bytes()
    with Toy(toy) as env:
        start = env.digest()
        assert env.call("read", {"key": 1})["result"] == {"k": 1, "v": "one"}
        for name, arguments, code in [
            ("nope", {}, "unknown_tool"),
            ("read", {}, "invalid_argument"),
            ("read", {"key": "1"}, "invalid_argument"),
            ("read", {"key": True}, "invalid_argument"),
            ("read", {"key": 1, "extra": 2}, "invalid_argument"),
            ("read", {"key": 1, "mode": "c"}, "invalid_argument"),
            ("read", {"key": 9}, "not_found"),
            ("write_then_fail", {"items": [{"sku": "x"}]}, "invalid_argument"),
            ("write_then_fail", {"items": [{"sku": "x", "quantity": 5}]}, "refused"),
        ]:
            result = env.call(name, arguments)
            assert not result["ok"] and result["error"]["code"] == code, (name, result)
        assert env.digest() == start
        env.db.execute("INSERT INTO t VALUES (2, 'two')")
        env.reset()
        assert env.digest() == start
    assert toy.read_bytes() == before


def test_undocumented_arguments_are_rejected():
    class Bad(Environment):
        @tool
        def f(self, x: int):
            """No argument docs."""

    with pytest.raises(TypeError, match="does not document x"):
        Bad.tool_schemas()


def test_unprefixed_text_sequences_take_a_width():
    assert Generator(kind="sequence", width=5).width == 5
    with pytest.raises(ValueError, match="Only sequences take a width"):
        Generator(kind="pattern", pattern="#####", width=5)


@pytest.fixture(scope="module")
def hotel(tmp_path_factory):
    work = tmp_path_factory.mktemp("hotel")
    source = create_example("hotel-hidden-rules", work / "environment")
    recipe = Recipe.model_validate_json((source / "recipe.json").read_text())
    result = build(source, recipe, work / "builds", allow_model=False)
    return source, recipe, work / "builds" / result["id"]


def test_hotel_tools_decide_bookings_from_the_reviewed_choices(hotel, tmp_path):
    _, recipe, built = hotel
    outcomes = tmp_path / "outcomes.json"
    decided = {"bookings": ("status", "room_upgraded")}
    outcomes.write_text(json.dumps(outcomes_from_recipe(recipe, decided)))
    with HotelEnvironment(built / "clean.sqlite", outcomes=outcomes) as env:
        signature = env.call("search_hotels", {"tier": "signature"})["result"][0]["id"]
        member = env.call("register_guest", {"name": "Ada Lovelace", "party_type": "solo"})
        guest = member["result"]["id"]
        booking = env.call(
            "request_booking", {"guest_id": guest, "hotel_id": signature, "nights": 2}
        )["result"]
        assert booking["status"] == "declined" and booking["guest_id"] == guest
        assert (
            env.call("request_booking", {"guest_id": guest, "hotel_id": signature, "nights": 9})[
                "error"
            ]["code"]
            == "invalid_argument"
        )
        assert env.call("list_bookings", {"guest_id": guest})["result"]["total"] == 1
    partial = tmp_path / "partial.json"
    partial.write_text(json.dumps(outcomes_from_recipe(recipe, {"bookings": ("status",)})))
    for path in (None, partial):
        with (
            HotelEnvironment(built / "clean.sqlite", outcomes=path) as env,
            pytest.raises(RuntimeError, match="outcomes file, with status, room_upgraded"),
        ):
            env.call("request_booking", {"guest_id": 1, "hotel_id": 1, "nights": 1})


def test_packaging_audits_tool_planting_and_catches_unplanted_tools(hotel, tmp_path):
    source, recipe, built = hotel
    receipt = package("hotel", built, source / "seed.sqlite", recipe, tmp_path / "pkg")
    assert receipt["data_audit_passed"] and receipt["tool_audit_passed"]
    environment = tmp_path / "pkg/environment"
    assert {p.name for p in environment.iterdir()} == {
        "database.sqlite",
        "policy.md",
        "tools.json",
        "hotel_env",
    }
    assert not (environment / "hotel_env/__pycache__").exists()
    # Tools that ignore the planted cases fail the same audit.
    unplanted = json.loads((tmp_path / "pkg/ground_truth/outcomes.json").read_text())
    for spec in unplanted["tables"]["bookings"]["fields"].values():
        spec["cases"] = []
    path = tmp_path / "unplanted.json"
    path.write_text(json.dumps(unplanted))
    from expander.toolkit.package import simulate_hotel

    result = tool_planting(
        "hotel", built / "clean.sqlite", path, recipe.hidden_rules, simulate_hotel
    )
    assert not result["audit"]["passed"]


def test_packaging_refuses_a_policy_that_discloses_a_rule(hotel, tmp_path, monkeypatch):
    source, recipe, built = hotel
    from expander.toolkit import hotel as module

    monkeypatch.setattr(module, "POLICY", module.POLICY + "\nFront desks often upgrade couples.\n")
    with pytest.raises(ValueError, match="agent view"):
        package("hotel", built, source / "seed.sqlite", recipe, tmp_path / "pkg")


@pytest.mark.skipif(not (FIXTURES / "chinook.sqlite").exists(), reason="Chinook fixture required")
def test_chinook_purchases_follow_catalog_prices_and_refuse_owned_tracks(tmp_path):
    recipe = Recipe.model_validate_json((ROOT / "recipes/chinook-store.json").read_text())
    outcomes = tmp_path / "outcomes.json"
    outcomes.write_text(json.dumps(outcomes_from_recipe(recipe, {"Customer": ("SupportRepId",)})))
    with ChinookEnvironment(FIXTURES / "chinook.sqlite", outcomes=outcomes) as env:
        owned = env.call("list_invoices", {"customer_id": 1})["result"][0]["InvoiceId"]
        track = env.call("get_invoice", {"invoice_id": owned})["result"]["lines"][0]["TrackId"]
        refused = env.call("purchase_tracks", {"customer_id": 1, "track_ids": [track]})
        assert refused["error"]["code"] == "already_owned"
        new = [t for t in range(1, 200) if not env.owned_tracks(1, [t])[str(t)]][:3]
        invoice = env.call("purchase_tracks", {"customer_id": 1, "track_ids": new})["result"]
        prices = [env.call("get_track", {"track_id": t})["result"]["UnitPrice"] for t in new]
        assert invoice["Total"] == round(sum(prices), 2) and len(invoice["lines"]) == 3
        assert (
            env.call("purchase_tracks", {"customer_id": 1, "track_ids": [1, 1]})["error"]["code"]
            == "invalid_argument"
        )
        taken = env.call("get_customer", {"customer_id": 2})["result"]["Email"]
        clash = env.call("update_customer_contact", {"customer_id": 1, "email": taken})
        assert clash["error"]["code"] == "email_in_use"
        reps = [
            env.call(
                "register_customer",
                {
                    "first_name": "A",
                    "last_name": f"B{i}",
                    "email": f"ab{i}@example.invalid",
                    "country": "Brazil",
                },
            )["result"]["SupportRepId"]
            for i in range(40)
        ]
        assert reps.count(4) >= 30


@pytest.mark.skipif(
    not (FIXTURES / "northwind.sqlite").exists(), reason="Northwind fixture required"
)
def test_northwind_orders_move_stock_and_only_unshipped_orders_change(tmp_path):
    recipe = Recipe.model_validate_json((ROOT / "recipes/northwind-trading.json").read_text())
    outcomes = tmp_path / "outcomes.json"
    outcomes.write_text(
        json.dumps(
            outcomes_from_recipe(recipe, {"Orders": ("ShipVia",), "Order Details": ("Discount",)})
        )
    )
    with NorthwindEnvironment(FIXTURES / "northwind.sqlite", outcomes=outcomes) as env:
        product = env.call("search_products", {"category": "Beverages"})["result"][0]
        stock = product["UnitsInStock"]
        customer = env.call("find_customers", {"company": "Around the Horn"})["result"][0]
        order = env.call(
            "place_order",
            {
                "customer_id": customer["CustomerID"],
                "items": [{"product_id": product["ProductID"], "quantity": 2}],
            },
        )["result"]
        assert order["ShipCountry"] == "UK" and order["ShippedDate"] is None
        assert order["lines"][0]["UnitPrice"] == product["UnitPrice"]
        assert (
            env.call("get_product", {"product_id": product["ProductID"]})["result"]["UnitsInStock"]
            == stock - 2
        )
        too_many = env.call(
            "place_order",
            {
                "customer_id": customer["CustomerID"],
                "items": [{"product_id": product["ProductID"], "quantity": 10**6}],
            },
        )
        assert too_many["error"]["code"] == "insufficient_stock"
        assert env.call("cancel_order", {"order_id": order["OrderID"]})["ok"]
        assert (
            env.call("get_product", {"product_id": product["ProductID"]})["result"]["UnitsInStock"]
            == stock
        )
        shipped = env.row("SELECT OrderID FROM Orders WHERE ShippedDate IS NOT NULL")["OrderID"]
        assert env.call("cancel_order", {"order_id": shipped})["error"]["code"] == "already_shipped"
