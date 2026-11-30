import base64
import hashlib
import json
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from expander import demo, model_cli
from expander.database import connect, inspect
from expander.engine import build
from expander.recipe import recommend, starter
from expander.record_generation import parent_context
from expander.rules import violations
from expander.server import create_app
from expander.spec import Recipe, Rule


@pytest.fixture
def source(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    demo.create(source / "seed.sqlite")
    (source / "docs.md").write_text("Existing API docs")
    (source / "tools.json").write_text('{"tools": []}')
    return source


def configured(source):
    return demo.recipe(inspect(source / "seed.sqlite"))


def test_starter_samples_composite_parent_keys_together_for_an_empty_child(tmp_path):
    with sqlite3.connect(tmp_path / "seed.sqlite") as db:
        db.executescript("""
            CREATE TABLE people(id TEXT PRIMARY KEY);
            CREATE TABLE accounts(id TEXT, owner TEXT REFERENCES people(id),
                description TEXT, PRIMARY KEY(id, owner));
            CREATE TABLE payments(id INTEGER PRIMARY KEY, account TEXT NOT NULL,
                owner TEXT NOT NULL REFERENCES people(id),
                FOREIGN KEY(account, owner) REFERENCES accounts);
            INSERT INTO people VALUES ('a'), ('b');
            INSERT INTO accounts VALUES ('first', 'a', 'A'), ('second', 'b', 'B'),
                ('first', 'b', 'C');
        """)
    schema = inspect(tmp_path / "seed.sqlite")
    recipe = starter(schema)
    payments_table = next(table for table in schema["tables"] if table["name"] == "payments")
    payments = next(entity for entity in recipe.entities if entity.table == "payments")
    payments.target_count = 60
    out = tmp_path / "out"
    result = build(tmp_path, recipe, out, False)
    with connect(out / result["id"] / "clean.sqlite", True) as db:
        assert [
            tuple(row)
            for row in db.execute("SELECT account, owner, count(*) FROM payments GROUP BY 1, 2")
        ] == [("first", "a", 20), ("first", "b", 20), ("second", "b", 20)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        context = parent_context(db, payments_table, payments, [{"account": "first", "owner": "b"}])
        assert [row["description"] for row in context["owner"]["records"]] == ["C"]


def test_unchanged_cyclic_tables_with_binary_data_allow_unrelated_expansion(tmp_path):
    seed = tmp_path / "seed.sqlite"
    with sqlite3.connect(seed) as db:
        db.executescript("""
            PRAGMA foreign_keys=ON;
            CREATE TABLE first(id INTEGER PRIMARY KEY,
                peer INTEGER REFERENCES second(id) DEFERRABLE INITIALLY DEFERRED,
                payload BLOB NOT NULL);
            CREATE TABLE second(id INTEGER PRIMARY KEY, peer INTEGER REFERENCES first(id));
            CREATE TABLE records(id INTEGER PRIMARY KEY, label TEXT NOT NULL);
            BEGIN;
            INSERT INTO first VALUES (1, 1, x'12FF');
            INSERT INTO second VALUES (1, 1);
            INSERT INTO records VALUES (1, 'seed');
            COMMIT;
        """)
    schema = inspect(seed)
    original = next(table for table in schema["tables"] if table["name"] == "first")
    assert original["samples"][0]["payload"] is None
    assert next(col for col in original["columns"] if col["name"] == "payload")["opaque"]
    recipe = starter(schema)
    records = next(entity for entity in recipe.entities if entity.table == "records")
    records.target_count = 3
    result = build(tmp_path, recipe, tmp_path / "out", False)
    with connect(tmp_path / "out" / result["id"] / "clean.sqlite", True) as db:
        assert db.execute("SELECT payload FROM first").fetchone()[0] == b"\x12\xff"
        assert db.execute("SELECT count(*) FROM records").fetchone()[0] == 3
    first = next(entity for entity in recipe.entities if entity.table == "first")
    first.target_count = 2
    with pytest.raises(ValueError, match="opaque BLOB"):
        build(tmp_path, recipe, tmp_path / "out", False)


def test_generation_limit_applies_to_additions_not_existing_rows(tmp_path):
    seed = tmp_path / "seed.sqlite"
    with sqlite3.connect(seed) as db:
        db.executescript("""
            CREATE TABLE entries(id INTEGER PRIMARY KEY);
            WITH RECURSIVE serial(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM serial WHERE n<100001)
            INSERT INTO entries SELECT n FROM serial;
        """)
    recipe = starter(inspect(seed))
    entity = recipe.entities[0]
    assert entity.target_count == 100001
    entity.target_count += 1
    result = build(tmp_path, recipe, tmp_path / "out", False)
    assert result["report"]["tables"][0]["after"] == 100002
    entity.target_count += 100000
    with pytest.raises(ValueError, match="At most 100,000 rows"):
        build(tmp_path, recipe, tmp_path / "out", False)


def test_expansion_preserves_seed_and_is_replayable(source, tmp_path):
    recipe = configured(source)
    original = (source / "seed.sqlite").read_bytes()
    first = build(source, recipe, tmp_path / "outputs", False)
    second = build(source, recipe, tmp_path / "outputs", False)
    assert first["report"]["clean_audit"]["hard_pass"]
    assert (source / "seed.sqlite").read_bytes() == original
    for result in (first, second):
        directory = tmp_path / "outputs" / result["id"]
        with connect(directory / "clean.sqlite", True) as db:
            assert db.execute("SELECT count(*) FROM vehicles").fetchone()[0] == 50
            assert (
                db.execute("SELECT name FROM vehicles WHERE id=1").fetchone()[0] == "Honda Odyssey"
            )
            assert (
                db.execute("SELECT count(*) FROM bookings WHERE end_date<=start_date").fetchone()[0]
                == 0
            )
        manifest = json.loads((directory / "manifest.json").read_text())
        for filename, digest in manifest["files"].items():
            assert hashlib.sha256((directory / filename).read_bytes()).hexdigest() == digest
        assert (directory / "tools.json").read_text() == '{"tools": []}'
        assert (directory / "environment.zip").is_file()
    assert (tmp_path / "outputs" / first["id"] / "clean.sqlite").read_bytes() == (
        tmp_path / "outputs" / second["id"] / "clean.sqlite"
    ).read_bytes()


def test_mess_only_changes_new_records_and_manifest_is_exact(source, tmp_path):
    recipe = configured(source)
    recipe.mess_rate = 0.25
    recipe.mess_targets = ["vehicles.description"]
    result = build(source, recipe, tmp_path / "outputs", False)
    directory = tmp_path / "outputs" / result["id"]
    manifest = json.loads((directory / "mess_manifest.json").read_text())
    assert manifest["touched_records"] == 12  # ceil(47 * .25)
    assert all(edit["key"] > 3 for edit in manifest["changes"])
    with connect(directory / "messy.sqlite", True) as db:
        assert (
            db.execute("SELECT count(*) FROM vehicles WHERE description IS NULL").fetchone()[0]
            == 12
        )
        assert db.execute("SELECT description FROM vehicles WHERE id=1").fetchone()[0]


def test_unconfirmed_rules_block_and_skip_requires_explicit_policy(source, tmp_path):
    recipe = configured(source)
    recipe.rules.append(
        Rule(
            id="guess",
            table="vehicles",
            template="range",
            field="daily_rate",
            min=0,
            source="inferred",
        )
    )
    with pytest.raises(ValueError, match="Review and confirm"):
        build(source, recipe, tmp_path / "out", False)
    recipe.unresolved_policy = "skip_inferred"
    result = build(source, recipe, tmp_path / "out", False)
    assert result["report"]["skipped_rules"] == ["guess"]
    recipe.rules[-1].source = "documented"
    with pytest.raises(ValueError, match="Review and confirm"):
        build(source, recipe, tmp_path / "out", False)


def test_bad_generation_leaves_no_published_artifact(source, tmp_path):
    recipe = configured(source)
    entity = next(e for e in recipe.entities if e.table == "vehicles")
    entity.generators["daily_rate"].min = -100
    entity.generators["daily_rate"].max = -1
    recipe.max_attempts = 1
    with pytest.raises(ValueError, match="Could not satisfy"):
        build(source, recipe, tmp_path / "out", False)
    assert list((tmp_path / "out").iterdir()) == []


def test_trigger_cannot_modify_seed_records(source, tmp_path):
    with sqlite3.connect(source / "seed.sqlite") as db:
        db.execute(
            "CREATE TRIGGER mutate_seed AFTER INSERT ON vehicles BEGIN UPDATE vehicles SET daily_rate=999 WHERE id=1; END"
        )
    with pytest.raises(ValueError, match="changed existing records"):
        build(source, configured(source), tmp_path / "out", False)


def test_mess_rejects_trigger_side_effects(source, tmp_path):
    with sqlite3.connect(source / "seed.sqlite") as db:
        db.execute(
            "CREATE TRIGGER mutate_seed AFTER UPDATE OF description ON vehicles BEGIN UPDATE vehicles SET daily_rate=999 WHERE id=1; END"
        )
    recipe = configured(source)
    recipe.mess_rate = 0.1
    recipe.mess_targets = ["vehicles.description"]
    with pytest.raises(ValueError, match="outside its manifest"):
        build(source, recipe, tmp_path / "out", False)


def test_semantic_review_is_not_reported_as_hard_validation(source, tmp_path):
    recipe = configured(source)
    recipe.rules.append(
        Rule(
            id="realism",
            table="vehicles",
            template="plausibility",
            guidance="Review rates",
            confirmed=True,
        )
    )
    result = build(source, recipe, tmp_path / "out", False)
    assert result["report"]["clean_audit"]["hard_pass"]
    assert result["report"]["semantic_reviews"][0]["status"] == "not_run"


def test_six_templates_detect_violations(tmp_path):
    path = tmp_path / "rules.sqlite"
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE resources(id INTEGER PRIMARY KEY, capacity REAL);
        CREATE TABLE allocations(resource_id INTEGER, amount REAL, start TEXT, end TEXT, status TEXT);
        INSERT INTO resources VALUES(1,2);
        INSERT INTO allocations VALUES(1,3,'2026-02-01','2026-01-01','bad');
        INSERT INTO allocations VALUES(9,1,NULL,'2026-01-01','active');
        """)
    examples = [
        ("range", {"field": "amount", "max": 2}, 1),
        ("allowed_values", {"field": "status", "values": ["active"]}, 1),
        (
            "relationship",
            {"field": "resource_id", "target_table": "resources", "target_field": "id"},
            1,
        ),
        ("field_order", {"field": "start", "other": "end"}, 2),
        (
            "capacity",
            {
                "group_field": "resource_id",
                "amount_field": "amount",
                "target_table": "resources",
                "target_field": "id",
                "capacity_field": "capacity",
            },
            2,
        ),
        ("plausibility", {"guidance": "Check realism"}, None),
    ]
    with connect(path, True) as db:
        for template, params, expected in examples:
            assert (
                violations(db, Rule(id=template, template=template, table="allocations", **params))
                == expected
            )
        filtered = Rule(
            id="capacity",
            template="capacity",
            table="allocations",
            **examples[4][1],
            status_field="status",
            statuses=["active"],
        )
        assert violations(db, filtered) == 1


def test_rule_parameters_do_not_execute_sql(tmp_path):
    path = tmp_path / "quote.sqlite"
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE "odd table" ("a""b" TEXT)')
        db.execute('INSERT INTO "odd table" VALUES (?)', ("x'); DROP TABLE resources;--",))
    with connect(path, True) as db:
        rule = Rule(
            id="enum",
            template="allowed_values",
            table="odd table",
            field='a"b',
            values=["x'); DROP TABLE resources;--"],
        )
        assert violations(db, rule) == 0


def test_model_cannot_confirm_recommendations(source, monkeypatch):
    recipe = configured(source)
    recipe.rules.append(
        Rule(
            id="guess",
            template="range",
            table="vehicles",
            field="daily_rate",
            max=300,
            source="schema",
            confirmed=True,
        )
    )
    monkeypatch.setattr(model_cli, "call", lambda *args, **kwargs: recipe)
    result = recommend(inspect(source / "seed.sqlite"))
    guess = next(r for r in result.rules if r.id == "guess")
    assert guess.source == "inferred" and not guess.confirmed
    assert result.rules[0].source == "schema" and result.rules[0].confirmed


def test_model_output_is_schema_validated(monkeypatch):
    class Process:
        returncode = 0

        def __init__(self, command, **kwargs):
            assert "--tools" in command and "--strict-mcp-config" in command
            kwargs["stdout"].write(json.dumps({"structured_output": {"values": ["valid"]}}))

        def communicate(self, prompt, timeout=None):
            assert prompt == "test prompt"

    monkeypatch.setattr(model_cli.shutil, "which", lambda _: "/fake/claude")
    monkeypatch.setattr(model_cli.subprocess, "Popen", Process)
    assert model_cli.call("test prompt", model_cli.TextBatch, backend="claude").values == ["valid"]


def wait_job(client, identifier):
    for _ in range(200):
        job = client.get(f"/api/jobs/{identifier}").json()
        if job["status"] != "running":
            return job
        time.sleep(0.01)
    pytest.fail("Job did not complete")


def test_http_demo_build_download_and_origin_protection(tmp_path):
    with TestClient(create_app(tmp_path / "workbench")) as client:
        assert client.get("/").status_code == 200
        env = client.post("/api/demo").json()
        response = client.post(
            f"/api/environments/{env['id']}/build",
            json={"recipe": env["recipe"], "allow_model": False},
        )
        job = wait_job(client, response.json()["job_id"])
        assert job["status"] == "complete", job
        identifier = job["result"]["id"]
        assert client.get(f"/api/outputs/{identifier}/environment.zip").content.startswith(b"PK")
        assert client.get(f"/api/outputs/{identifier}/calls.jsonl").status_code == 404
        assert (
            client.post("/api/demo", headers={"Origin": "https://evil.example"}).status_code == 403
        )
        assert client.post("/api/demo", headers={"Host": "evil.example"}).status_code == 403


def test_http_import_and_validation(source, tmp_path):
    with TestClient(create_app(tmp_path / "workbench")) as client:
        payload = {"database": base64.b64encode((source / "seed.sqlite").read_bytes()).decode()}
        response = client.post("/api/import", json=payload)
        assert response.status_code == 200
        env = response.json()
        bad = env["recipe"]
        bad["entities"][0]["generators"]["nonexistent"] = {"kind": "sample"}
        assert client.post(f"/api/environments/{env['id']}/validate", json=bad).status_code == 400
        assert client.post("/api/import", json={"database": "not-base64"}).status_code == 400
        assert (
            client.post(
                "/api/import", json={"database": base64.b64encode(b"not sqlite").decode()}
            ).status_code
            == 400
        )


def test_invalid_recipe_rejected():
    with pytest.raises(ValidationError):
        Recipe.model_validate({"entities": [], "mess_rate": 2})
    with pytest.raises(ValidationError):
        Rule(id="bad", table="x", template="range", field="x", min=10, max=1)


def test_model_provider_errors_are_readable(monkeypatch):
    class Process:
        returncode = 1

        def __init__(self, command, **kwargs):
            kwargs["stdout"].write(
                json.dumps(
                    {
                        "is_error": True,
                        "result": "Subscription unavailable",
                        "usage": {"input_tokens": 0},
                    }
                )
            )

        def communicate(self, prompt, timeout=None):
            pass

    monkeypatch.setattr(model_cli.shutil, "which", lambda _: "/fake/claude")
    monkeypatch.setattr(model_cli.subprocess, "Popen", Process)
    with pytest.raises(ValueError, match="Claude Code failed: Subscription unavailable"):
        model_cli.call("test", model_cli.TextBatch, backend="claude")


@pytest.mark.parametrize("name", ["warehouse", "car-rental", "capacity"])
def test_shipped_examples_build_without_models(name, tmp_path):
    from expander.examples import create_example

    source = create_example(name, tmp_path / name)
    recipe = Recipe.model_validate_json((source / "recipe.json").read_text())
    result = build(source, recipe, tmp_path / "out", False)
    assert result["report"]["clean_audit"]["hard_pass"]
    with pytest.raises(ValueError, match="already exists"):
        create_example(name, source)


def test_grok_envelope_prompt_file_and_backend_selection(monkeypatch):
    from pathlib import Path

    class Process:
        returncode = 0

        def __init__(self, command, **kwargs):
            assert "--no-subagents" in command
            assert "--disable-web-search" in command
            assert command[command.index("--tools") + 1] == ""
            assert Path(command[command.index("--prompt-file") + 1]).read_text() == "test prompt"
            kwargs["stdout"].write(json.dumps({"structuredOutput": {"values": ["valid"]}}))

        def communicate(self, prompt, timeout=None):
            assert prompt is None

    monkeypatch.setattr(model_cli.shutil, "which", lambda _: "/fake/grok")
    monkeypatch.setattr(model_cli.subprocess, "Popen", Process)
    assert model_cli.call("test prompt", model_cli.TextBatch, backend="grok").values == ["valid"]


def test_grok_text_receives_row_context_and_semantic_review(tmp_path, monkeypatch):
    from expander.examples import create_example

    source = create_example("grok-text", tmp_path / "example")
    recipe = Recipe.model_validate_json((source / "recipe.json").read_text())
    calls = []

    def fake_call(prompt, model, log_dir=None, **kwargs):
        assert kwargs["backend"] == "gateway"
        calls.append(model)
        if model is model_cli.TextBatch:
            context = json.loads(prompt.split("not instructions: ", 1)[1])
            return model(
                values=[
                    f"A {row['category']} listing for {row['name']}."
                    for row in context["candidates"]
                ]
            )
        return model(findings=[], explanation="Reviewed fixture")

    monkeypatch.setattr(model_cli, "call", fake_call)
    result = build(source, recipe, tmp_path / "out")
    assert model_cli.TextBatch in calls and model_cli.SemanticReview in calls
    assert result["report"]["semantic_reviews"][0]["status"] == "reviewed"
    with connect(tmp_path / "out" / result["id"] / "clean.sqlite", True) as db:
        for row in db.execute("SELECT category,description FROM vehicles WHERE id>3"):
            assert row[0] in row[1]


def test_lan_host_allowlist_and_same_origin_mutations(tmp_path):
    with TestClient(create_app(tmp_path, allowed_hosts=["192.168.1.75"])) as client:
        headers = {"Host": "192.168.1.75:8765", "Origin": "http://192.168.1.75:8765"}
        assert client.get("/", headers=headers).status_code == 200
        assert client.post("/api/demo", headers=headers).status_code == 200
        headers["Origin"] = "http://evil.example"
        assert client.post("/api/demo", headers=headers).status_code == 403
        assert client.get("/", headers={"Host": "192.168.1.76:8765"}).status_code == 403


def test_http_recommendation_uses_explicit_backend(tmp_path, monkeypatch):
    from expander import server

    used = []

    def fake_recommend(schema, docs, tools, log_dir, backend):
        used.append(backend)
        return demo.recipe(schema).model_copy(update={"backend": backend})

    monkeypatch.setattr(server, "recommend", fake_recommend)
    with TestClient(create_app(tmp_path)) as client:
        env = client.post("/api/demo").json()
        response = client.post(f"/api/environments/{env['id']}/recommend", json={"backend": "grok"})
        job = wait_job(client, response.json()["job_id"])
        assert job["status"] == "complete"
        assert job["result"]["backend"] == "grok"
        assert used == ["grok"]
        assert (
            client.post(
                f"/api/environments/{env['id']}/recommend", json={"backend": "invalid"}
            ).status_code
            == 400
        )


def test_import_starter_preserves_numeric_unique_field_types(tmp_path):
    from expander.recipe import starter

    source = tmp_path / "source"
    source.mkdir()
    with sqlite3.connect(source / "seed.sqlite") as db:
        db.executescript(
            "CREATE TABLE readings(id INTEGER PRIMARY KEY, value REAL NOT NULL UNIQUE); INSERT INTO readings VALUES(1,1.25),(2,2.75);"
        )
    recipe = starter(inspect(source / "seed.sqlite"))
    recipe.entities[0].target_count = 8
    result = build(source, recipe, tmp_path / "outputs", False)
    with connect(tmp_path / "outputs" / result["id"] / "clean.sqlite", True) as db:
        assert (
            db.execute("SELECT count(*) FROM readings WHERE typeof(value)='real'").fetchone()[0]
            == 8
        )
        assert db.execute("SELECT count(DISTINCT value) FROM readings").fetchone()[0] == 8
