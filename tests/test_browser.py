"""Exercise the real browser editor and server without making model calls."""

import socket
import subprocess
import sys
import time
import urllib.request

import pytest
from playwright.sync_api import expect, sync_playwright


@pytest.fixture(scope="module")
def live_server(tmp_path_factory):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "expander.cli",
            "serve",
            "--port",
            str(port),
            "--root",
            str(tmp_path_factory.mktemp("browser")),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(url, timeout=1).close()
                break
            except OSError:
                time.sleep(0.05)
        else:
            pytest.fail("Workbench server did not start")
        yield url
    finally:
        process.terminate()
        process.wait(timeout=10)


@pytest.fixture
def page(live_server):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        page.goto(live_server)
        yield page
        browser.close()


def load_demo_review(page):
    page.get_by_role("button", name="Try the example").click()
    expect(page.locator("#scale-view")).to_be_visible()
    page.get_by_role("button", name="Review expansion").click()
    expect(page.locator("#review-view")).to_be_visible()


def test_demo_edit_generate_and_download(page):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    load_demo_review(page)
    entity = page.locator(".entity").filter(
        has=page.get_by_role("heading", name="vehicles", exact=True)
    )
    entity.locator("summary").click()
    field = entity.locator(".field-row").filter(has=page.get_by_text("daily_rate", exact=True))
    field.get_by_label("Generator", exact=True).select_option("integer")
    expect(entity.locator("details")).to_have_attribute("open", "")
    field.get_by_label("Minimum", exact=True).fill("80")
    field.get_by_label("Maximum", exact=True).fill("200")
    field.get_by_label("Maximum", exact=True).press("Tab")
    page.get_by_role("button", name="Add rule").click()
    rule = page.locator(".rule").last
    rule.get_by_label("Template", exact=True).select_option("allowed_values")
    rule.get_by_label("Table", exact=True).select_option("vehicles")
    rule.get_by_label("field", exact=True).select_option("category")
    rule.get_by_label("values (JSON array)").fill('["compact","van","suv"]')
    rule.get_by_label("values (JSON array)").press("Tab")
    rule.get_by_label("Reviewed and ready to use").check()
    page.get_by_role("button", name="Create expanded database").click()
    expect(page.get_by_role("heading", name="Your expanded database is ready.")).to_be_visible(
        timeout=20000
    )
    with page.expect_download() as download:
        page.get_by_role("link", name="Full package + audit report").click()
    assert download.value.suggested_filename == "environment.zip"
    page.reload()
    expect(page.get_by_role("heading", name="Your expanded database is ready.")).to_be_visible()
    assert not errors
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_review_policy_blocks_unreviewed_rules_and_restores_draft(page):
    load_demo_review(page)
    page.get_by_role("button", name="Add rule").click()
    expect(page.get_by_role("button", name="Create expanded database")).to_be_disabled()
    expect(page.locator("#review-blockers")).to_contain_text("rule needs your review")
    page.reload()
    expect(page.locator(".rule")).to_have_count(4)
    page.get_by_role("button", name="Choose the size", exact=False).click()
    page.get_by_text("Preview your existing data", exact=True).click()
    expect(page.locator("#seed-tables")).to_contain_text("Honda Odyssey")


def test_mobile_layout(page):
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    load_demo_review(page)
    page.get_by_role("button", name="Add rule").click()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    expect(page.get_by_role("button", name="Create expanded database")).to_be_visible()


def test_model_backend_selection_is_saved_with_recipe(page):
    load_demo_review(page)
    expect(page.get_by_label("Model backend")).to_have_value("grok")
    expect(page.locator("#recommend-button")).to_have_text("Suggest with Grok")
    page.get_by_label("Model backend").select_option("claude")
    expect(page.locator("#recommend-button")).to_have_text("Suggest with Claude Code")
    page.reload()
    expect(page.get_by_label("Model backend")).to_have_value("claude")
    page.get_by_label("Model backend").select_option("grok")
    assert (
        page.evaluate("JSON.parse(localStorage.getItem('expander-draft-v1')).recipe.backend")
        == "grok"
    )


@pytest.mark.parametrize("offline", [False, True])
def test_presentation_navigation_and_offline_support(page, live_server, offline):
    from pathlib import Path

    address = (
        (Path(__file__).parents[1] / "expander/web/presentation.html").as_uri()
        if offline
        else live_server + "/presentation.html"
    )
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on(
        "console", lambda message: errors.append(message.text) if message.type == "error" else None
    )
    page.goto(address)
    expect(page.locator(".slide:visible")).to_have_count(1)
    expect(page.locator("#page-info")).to_have_text("01 / 17")
    expect(page.get_by_role("button", name="Previous slide")).to_be_disabled()
    page.keyboard.press("ArrowRight")
    expect(page.locator("#page-info")).to_have_text("02 / 17")
    page.keyboard.press("ArrowLeft")
    expect(page.locator("#page-info")).to_have_text("01 / 17")
    page.get_by_role("button", name="All slides").click()
    page.locator(".index-list button").filter(has_text="Capacity example").click()
    expect(page.locator(".slide:visible h2")).to_contain_text("seats")
    page.reload()
    expect(page.locator(".slide:visible h2")).to_contain_text("seats")
    page.keyboard.press("End")
    expect(page.get_by_role("button", name="Next slide")).to_be_disabled()
    page.keyboard.press("Home")
    for width in (1440, 728, 390):
        page.set_viewport_size({"width": width, "height": 900})
        for index in range(17):
            page.evaluate("location.hash = '#slide-' + " + str(index + 1))
            expect(page.locator("#page-info")).to_have_text(f"{index + 1:02d} / 17")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (
                width,
                index,
            )
    page.emulate_media(media="print")
    expect(page.locator(".slide:visible")).to_have_count(17)
    assert not errors


@pytest.fixture
def ordinary_database(tmp_path):
    import sqlite3

    path = tmp_path / "library.sqlite"
    with sqlite3.connect(path) as db:
        db.executescript("""
          CREATE TABLE publishers(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, note TEXT);
          CREATE TABLE books(id INTEGER PRIMARY KEY, publisher_id INTEGER NOT NULL REFERENCES publishers,
                             title TEXT NOT NULL, price REAL NOT NULL CHECK(price>=0));
          INSERT INTO publishers VALUES(1,'First press',NULL),(2,'Second press',NULL);
          INSERT INTO books VALUES(1,1,'First title',12),(2,2,'Second title',20);
        """)
    return path


def test_upload_ordinary_database_expand_and_download(page, ordinary_database, tmp_path):
    import hashlib
    import sqlite3

    original = hashlib.sha256(ordinary_database.read_bytes()).hexdigest()
    expect(page.get_by_role("heading", name="Expand your SQLite database.")).to_be_visible()
    expect(page.get_by_role("button", name="Read database")).to_be_disabled()
    page.get_by_label("SQLite database", exact=True).set_input_files(ordinary_database)
    page.get_by_role("button", name="Read database").click()
    expect(page.locator("#scale-view")).to_be_visible()
    expect(page.get_by_role("button", name="Review expansion")).to_be_disabled()
    page.get_by_role("button", name="2×", exact=True).click()
    page.get_by_label("New rows for publishers").fill("3")
    page.get_by_label("New rows for books").fill("18")
    expect(page.locator("#scale-total")).to_contain_text("21 new rows")
    page.get_by_role("button", name="Review expansion").click()
    expect(page.locator("#review-summary")).to_contain_text("4 existing + 21 new = 25 final rows")
    expect(page.locator("#review-blockers")).to_be_empty()
    page.get_by_role("button", name="Create expanded database").click()
    expect(page.get_by_role("heading", name="Your expanded database is ready.")).to_be_visible(
        timeout=20000
    )
    with page.expect_download() as download:
        page.get_by_role("link", name="Download expanded database").click()
    destination = tmp_path / "expanded.sqlite"
    download.value.save_as(destination)
    with sqlite3.connect(destination) as db:
        assert db.execute("SELECT count(*) FROM publishers").fetchone()[0] == 5
        assert db.execute("SELECT count(*) FROM books").fetchone()[0] == 20
        assert db.execute("SELECT count(DISTINCT name) FROM publishers").fetchone()[0] == 5
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("SELECT name FROM publishers WHERE id=1").fetchone()[0] == "First press"
        assert (
            db.execute("SELECT count(*) FROM publishers WHERE note IS NOT NULL").fetchone()[0] == 0
        )
    assert hashlib.sha256(ordinary_database.read_bytes()).hexdigest() == original


def test_invalid_upload_can_be_replaced(page, ordinary_database, tmp_path):
    invalid = tmp_path / "broken.db"
    invalid.write_text("Not a database")
    page.get_by_label("SQLite database", exact=True).set_input_files(invalid)
    page.get_by_role("button", name="Read database").click()
    expect(page.locator("#import-error")).to_contain_text("not a database")
    page.get_by_label("SQLite database", exact=True).set_input_files(ordinary_database)
    page.get_by_role("button", name="Read database").click()
    expect(page.locator("#scale-view")).to_be_visible()


def test_ai_suggestions_preserve_chosen_scale_and_need_review(page):
    load_demo_review(page)
    recipe = page.evaluate("JSON.parse(localStorage.getItem('expander-draft-v1')).recipe")
    original = [e["target_count"] for e in recipe["entities"]]
    for entity in recipe["entities"]:
        entity["target_count"] = 999
    recipe["rules"].append(
        {
            "id": "ai-rate",
            "template": "range",
            "table": "vehicles",
            "field": "daily_rate",
            "min": 0,
            "max": None,
            "source": "inferred",
            "confirmed": False,
        }
    )
    page.route(
        "**/api/environments/*/recommend", lambda route: route.fulfill(json={"job_id": "mock-ai"})
    )
    page.route(
        "**/api/jobs/mock-ai",
        lambda route: route.fulfill(json={"status": "complete", "result": recipe}),
    )
    page.get_by_role("button", name="Suggest with Grok").click()
    expect(page.locator("#notice")).to_contain_text("Suggestions ready")
    stored = page.evaluate("JSON.parse(localStorage.getItem('expander-draft-v1')).recipe")
    assert [e["target_count"] for e in stored["entities"]] == original
    expect(page.get_by_role("button", name="Create expanded database")).to_be_disabled()
    page.locator(".rule").last.get_by_label("Reviewed and ready to use").check()
    expect(page.get_by_role("button", name="Create expanded database")).to_be_enabled()


def test_expanding_empty_required_field_has_actionable_guidance(page, tmp_path):
    import sqlite3

    path = tmp_path / "empty.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE notes(id INTEGER PRIMARY KEY, body TEXT NOT NULL)")
    page.get_by_label("SQLite database", exact=True).set_input_files(path)
    page.get_by_role("button", name="Read database").click()
    expect(page.locator("#scale-view")).to_be_visible()
    page.get_by_label("Expand notes", exact=True).check()
    page.get_by_role("button", name="Review expansion").click()
    expect(page.locator("#review-blockers")).to_contain_text(
        "notes.body has no existing values to copy"
    )
    expect(page.get_by_role("button", name="Create expanded database")).to_be_disabled()
