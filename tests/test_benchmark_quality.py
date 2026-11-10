import copy
import json
import sqlite3

from fastapi.testclient import TestClient

from expander.benchmark_quality import quality_report
from expander.engine import dump
from expander.server import create_app


def datasets():
    original = {
        "users": {"u0": {"email": "a@example.com", "orders": ["o0"], "payment_methods": {"p": {}}}},
        "products": {"product": {"variants": {"item": {}}}},
        "orders": {
            "o0": {
                "order_id": "o0",
                "user_id": "u0",
                "status": "delivered",
                "items": [{"product_id": "product", "item_id": "item", "price": 10}],
                "payment_history": [{"payment_method_id": "p"}],
                "fulfillments": [{"tracking_id": ["tracking"], "item_ids": ["item"]}],
            }
        },
    }
    expanded = copy.deepcopy(original)
    expanded["users"]["u1"] = {
        "email": "b@example.com",
        "orders": ["o1", "o2"],
        "payment_methods": {"p": {}},
    }
    for key in ("o1", "o2"):
        expanded["orders"][key] = {
            **copy.deepcopy(original["orders"]["o0"]),
            "order_id": key,
            "user_id": "u1",
        }
    return original, expanded


def test_quality_distinguishes_valid_growth_from_novelty_and_tracking_reuse():
    original, expanded = datasets()
    q = quality_report(original, expanded)
    assert q["preservation_rate"] == 1
    assert q["relationship_violation_totals"] == {"original": 0, "expanded": 0}
    assert q["novel_order_rate"] == 0
    assert q["distinct_generated_order_signatures"] == 1
    assert q["duplicate_content_rate"] == 0.5
    assert q["tracking"]["original"]["identifiers_shared_across_orders"] == 0
    assert q["tracking"]["expanded"]["identifiers_shared_across_orders"] == 1
    assert q["tracking"]["expanded"]["orders_with_shared_tracking"] == 3
    assert q["status_total_variation_distance"] == 0
    expanded["orders"]["o2"]["status"] = "cancelled"
    q = quality_report(original, expanded)
    assert q["novel_order_rate"] == 0.5
    assert q["status_total_variation_distance"] == 0.5


def test_quality_detects_mutation_and_broken_links():
    original, expanded = datasets()
    expanded["orders"]["o0"]["status"] = "pending"
    expanded["orders"]["o1"]["items"][0]["item_id"] = "absent"
    expanded["orders"]["o1"]["payment_history"][0]["payment_method_id"] = "absent"
    q = quality_report(original, expanded)
    assert q["preservation"]["orders"]["modified"] == 1
    assert q["relationship_violations"]["expanded"]["missing_item_variant"] == 1
    assert q["relationship_violations"]["expanded"]["missing_payment_method"] == 1


def test_database_browser_filters_inspects_and_checks_actual_sqlite(tmp_path):
    original, expanded = datasets()
    root = tmp_path / "case"
    root.mkdir()
    for label, data in (("original", original), ("expanded", expanded)):
        dump(root / f"{label}.json", data)
        with sqlite3.connect(root / f"{label}.sqlite") as db:
            for table, rows in data.items():
                db.execute(f'CREATE TABLE "{table}" (id TEXT PRIMARY KEY, payload TEXT)')
                db.executemany(
                    f'INSERT INTO "{table}" VALUES (?,?)',
                    [(k, json.dumps(v)) for k, v in rows.items()],
                )
    with TestClient(create_app(tmp_path / "web", benchmark_run=root)) as client:
        data = client.get("/api/benchmark/database/expanded/orders?origin=generated&limit=1").json()
        assert data["total"] == 2 and len(data["rows"]) == 1
        assert data["rows"][0]["origin"] == "generated"
        assert client.get("/api/benchmark/database/expanded/orders?q=o2").json()["total"] == 1
        assert (
            client.get("/api/benchmark/database/original/orders?origin=generated").json()["total"]
            == 0
        )
        record = client.get("/api/benchmark/record/expanded/orders/o1").json()
        assert record["matching_template_count"] == 1
        assert record["matching_original_order_templates"][0]["id"] == "o0"
        assert client.get("/api/benchmark/database/expanded/sqlite_schema").status_code == 400
        assert client.get("/api/benchmark/database/expanded/orders?limit=1000").status_code == 422
        assert client.get("/api/benchmark/record/expanded/orders/missing").status_code == 404
        q = client.get("/api/benchmark/quality").json()
        assert q["sqlite_integrity"] == {"original": "ok", "expanded": "ok"}
        assert all(q["sqlite_payload_matches_json"].values())
        assert client.get("/api/benchmark/download/quality.json").json()["novel_order_rate"] == 0
        with sqlite3.connect(root / "expanded.sqlite") as db:
            db.execute("DELETE FROM orders WHERE id='o2'")
        assert not client.get("/api/benchmark/quality").json()["sqlite_payload_matches_json"][
            "expanded"
        ]
