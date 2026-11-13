import copy
import json
import sqlite3
from pathlib import Path

import pytest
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


def test_identity_audit_reports_actual_collapsed_data_without_generator_labels():
    from expander.benchmark_quality import customer_diversity

    users = {
        str(i): {"name": {"first_name": "Alex", "last_name": "Lee"}, "email": email}
        for i, email in enumerate(("alex.lee@example.com", "alex_lee@gmail.com", "al@outlook.com"))
    }
    report = customer_diversity(users)
    assert report["email_domain_count"] == report["email_format_count"] == 3
    assert report["without_numeric_suffix"] == 3
    for user in users.values():
        user["email"] = "alex.lee.123@example.com"
    report = customer_diversity(users)
    assert report["email_domain_count"] == report["email_format_count"] == 1
    assert report["duplicate_emails"] == 2
    assert report["numeric_suffixes"] == 3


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


def test_real_benchmark_diversity_page_and_record_inspection(tmp_path):
    from playwright.sync_api import expect, sync_playwright

    from expander.benchmark import prepare

    checkout = Path(__file__).resolve().parents[1] / "runs/tau-bench-upstream"
    if not checkout.exists():
        pytest.skip("Pinned upstream checkout is required for benchmark integration")
    pytest.importorskip("litellm")
    root = tmp_path / "case"
    prepare(checkout, root)
    with TestClient(create_app(tmp_path / "web", benchmark_run=root)) as client:
        q = client.get("/api/benchmark/quality").json()
        added = q["customer_diversity"]["generated"]
        assert added["email_domain_count"] == 6 and added["email_format_count"] == 8
        assert added["numeric_suffixes"] and added["without_numeric_suffix"]
        assert q["novel_basket_rate"] == 1 and q["duplicate_basket_rate"] == 0
        assert q["generation"]["validation"]["errors"] == {}
        assert q["generation"]["behavior_probes"]["failures"] == []
        assert all(q["sqlite_payload_matches_json"].values())
        for example in q["diversity_examples"]:
            assert (
                example["user_id"] not in json.loads((root / "original.json").read_text())["users"]
            )
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))

            def serve(route):
                response = client.request(route.request.method, route.request.url)
                route.fulfill(
                    status=response.status_code,
                    headers={"content-type": response.headers.get("content-type", "")},
                    body=response.content,
                )

            page.route("http://testserver/**", serve)
            page.goto("http://testserver/benchmark.html")
            expect(page.locator("#identity-coverage")).to_have_text("6 domains · 8 formats")
            expect(page.locator("#basket-coverage")).to_have_text("1,000 / 1,000")
            expect(page.locator("#diversity-examples tbody tr")).to_have_count(12)
            page.locator("#diversity-examples .record-link").first.click()
            expect(page.locator("#record-dialog")).to_be_visible()
            expect(page.locator("#record-json")).to_contain_text('"email"')
            page.locator("#close-record").click()
            page.locator("#diversity").scroll_into_view_if_needed()
            page.screenshot(path=str(tmp_path / "benchmark-diversity-desktop.png"))
            for width in (1440, 768, 390):
                page.set_viewport_size({"width": width, "height": 900})
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
            page.locator("#diversity").scroll_into_view_if_needed()
            page.screenshot(path=str(tmp_path / "benchmark-diversity-mobile.png"))
            browser.close()
            assert not errors
