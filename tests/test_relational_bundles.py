import json
import sqlite3
import subprocess
import sys

import pytest

from expander.spec import Generator, Recipe


def cli(*args, success=True):
    result = subprocess.run(
        [sys.executable, "-m", "expander.cli", *map(str, args)],
        capture_output=True,
        text=True,
        check=False,
    )
    if success:
        assert result.returncode == 0, result.stderr
    else:
        assert result.returncode != 0, result.stdout
    return result


@pytest.fixture
def repair_shop(tmp_path):
    path = tmp_path / "source.sqlite"
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE parts(
                id INTEGER PRIMARY KEY, market TEXT NOT NULL, price REAL NOT NULL
            );
            CREATE TABLE unit_codes(code INTEGER PRIMARY KEY);
            CREATE TABLE jobs(
                tenant TEXT NOT NULL, ticket INTEGER NOT NULL, market TEXT NOT NULL,
                status TEXT NOT NULL, total REAL NOT NULL, labor REAL NOT NULL,
                PRIMARY KEY(tenant, ticket)
            ) WITHOUT ROWID;
            CREATE TABLE materials(
                id INTEGER PRIMARY KEY, tenant TEXT NOT NULL, ticket INTEGER NOT NULL,
                market TEXT NOT NULL, part INTEGER NOT NULL REFERENCES parts(id),
                price REAL NOT NULL,
                units INTEGER NOT NULL REFERENCES unit_codes(code) DEFERRABLE INITIALLY DEFERRED,
                FOREIGN KEY(tenant, ticket) REFERENCES jobs
            );
            CREATE TABLE time_log(
                id INTEGER PRIMARY KEY, tenant TEXT NOT NULL, ticket INTEGER NOT NULL,
                hours REAL NOT NULL, FOREIGN KEY(tenant, ticket) REFERENCES jobs
            );
            INSERT INTO parts VALUES (1,'west',0.125),(2,'east',0.375);
            INSERT INTO unit_codes VALUES (1);
            INSERT INTO jobs VALUES ('garage',1,'west','seed',99,0),('garage',2,'west','seed',0,0);
            INSERT INTO materials VALUES (1,'garage',1,'west',1,0.125,1);
            CREATE TRIGGER misroute AFTER INSERT ON materials
            WHEN NEW.id > 1 AND NEW.ticket > 2 AND EXISTS (
                SELECT 1 FROM jobs j WHERE j.tenant=NEW.tenant AND j.ticket=NEW.ticket
                    AND (j.status='blocked' OR (j.status='terminal' AND j.ticket>3))
            )
            BEGIN
                INSERT INTO materials VALUES (-NEW.id, 'garage', 2, 'west', 1, 0.125, 1);
            END;
        """)
    environment = tmp_path / "environment"
    recipe_path = environment / "recipe.json"
    cli("import", path, environment)
    starter = Recipe.model_validate_json(recipe_path.read_text())
    recipe = starter.model_dump()
    by_table = {e["table"]: e for e in recipe["entities"]}
    jobs, materials, hours = (by_table[t] for t in ("jobs", "materials", "time_log"))
    jobs["target_count"] += 3
    materials["target_count"] += 5
    hours["target_count"] += 3

    def set_fields(entity, **fields):
        entity["generators"].update(
            {name: Generator(**data).model_dump() for name, data in fields.items()}
        )

    set_fields(
        jobs,
        tenant={"kind": "choice", "values": ["garage"]},
        status={"kind": "choice", "values": ["blocked", "ready"], "sampling": "coverage"},
        total={"kind": "bound"},
        labor={"kind": "bound"},
    )
    bound_key = {"tenant": {"kind": "bound"}, "ticket": {"kind": "bound"}}
    set_fields(
        materials,
        **bound_key,
        market={"kind": "bound"},
        part={"kind": "bound"},
        price={"kind": "bound"},
        units={"kind": "choice", "values": [1]},
    )
    set_fields(hours, **bound_key, hours={"kind": "choice", "values": [0.125]})
    materials["diversity"] = [{"fields": ["id"], "unique": True}]

    owner = {
        "parent": "jobs",
        "fields": {"tenant": "tenant", "ticket": "ticket"},
        "source": "schema",
        "evidence": "Composite SQLite foreign key",
        "confirmed": True,
    }
    recipe["owned_children"] = [
        dict(
            owner,
            id="job-materials",
            child="materials",
            copied_fields={"market": "market"},
            count={
                "minimum": 1,
                "maximum": 3,
                "weights": {1: 1, 2: 1},
                "evidence": "Test policy, one to three materials per job",
            },
            totals=[
                {
                    "field": "total",
                    "factors": ["price", "units"],
                    "precision": 2,
                    "rounding": "half_up",
                }
            ],
            coverage=[{"parent_fields": ["status"], "child_fields": ["market"]}],
        ),
        dict(
            owner,
            id="job-hours",
            child="time_log",
            count={"minimum": 1, "maximum": 1, "evidence": "One time entry per new job"},
            totals=[
                {"field": "labor", "factors": ["hours"], "precision": 2, "rounding": "half_even"}
            ],
        ),
    ]
    recipe["eligible_references"] = [
        {
            "id": "market-parts",
            "table": "materials",
            "target_table": "parts",
            "fields": {"part": "id", "price": "price"},
            "match": {"market": "market"},
            "scope": "seed",
            "source": "documented",
            "confirmed": True,
            "evidence": "The stockroom can issue only parts stocked in the job's market",
        },
    ]
    recipe_path.write_text(json.dumps(recipe))
    return path, environment, recipe_path, recipe


def query(db, sql):
    return db.execute(sql).fetchall()


def test_fresh_schema_bundles_retry_and_external_audit(repair_shop, tmp_path):
    path, environment, recipe_path, _ = repair_shop
    original = path.read_bytes()
    output = tmp_path / "builds"
    result = json.loads(
        cli("build", environment, recipe_path, "--output", output, "--no-model").stdout
    )
    clean = output / result["id"] / "clean.sqlite"
    report = result["report"]
    assert report["bundles"][0]["rejected"] > 0
    assert any(
        "trigger side effects violated job-materials" in reason
        for reason in report["bundles"][0]["rejection_reasons"]
    )
    materials = report["joined_audit"]["owned_children"][0]
    assert materials["seed_total_exceptions"] == 1
    assert materials["affected_seed_parents"] == 0
    assert materials["generated_child_counts"] == {"1": 1, "2": 2}
    assert materials["joined_slices"][0]["generated"] == [{"values": ["ready", "west"], "count": 5}]
    assert path.read_bytes() == original

    totals = """
        SELECT j.ticket FROM jobs j LEFT JOIN materials m USING (tenant,ticket)
        WHERE j.ticket > 2 GROUP BY j.tenant,j.ticket
        HAVING j.total != round(coalesce(sum(m.price * m.units),0), 2)
    """
    ownership = """
        SELECT m.id FROM materials m JOIN parts p ON p.id=m.part
        WHERE m.id > 1 AND (m.market != p.market OR m.price != p.price)
    """
    affected = "SELECT id FROM materials WHERE ticket <= 2 AND id != 1"
    with sqlite3.connect(clean) as db:
        assert query(db, totals) == query(db, ownership) == query(db, affected) == []
        assert query(db, "PRAGMA foreign_key_check") == []
        assert query(db, "SELECT labor FROM jobs WHERE ticket > 2") == [(0.12,)] * 3
        assert query(
            db, "SELECT count(*) n FROM materials WHERE ticket > 2 GROUP BY ticket ORDER BY n"
        ) == [(1,), (2,), (2,)]
    assert json.loads(cli("audit", environment, recipe_path, clean).stdout)["hard_pass"]

    for label, edit, sql in [
        ("wrong-total", "UPDATE jobs SET total=total+1 WHERE ticket=3", totals),
        ("wrong-market", "UPDATE materials SET part=2 WHERE id=2", ownership),
        ("seed-parent", "UPDATE materials SET ticket=2 WHERE id=2", affected),
        ("missing-child", "DELETE FROM materials WHERE id=2", totals),
    ]:
        corrupted = tmp_path / f"{label}.sqlite"
        corrupted.write_bytes(clean.read_bytes())
        with sqlite3.connect(corrupted) as db:
            db.execute(edit)
            assert query(db, "PRAGMA foreign_key_check") == []
            assert query(db, sql)
        outcome = cli("audit", environment, recipe_path, corrupted, success=False)
        assert outcome.returncode == 1
        audit = json.loads(outcome.stdout)
        assert not audit["hard_pass"]
        if label == "seed-parent":
            check = audit["joined"]["owned_children"][0]
            assert check["affected_seed_parents"] == check["affected_seed_total_violations"] == 1


@pytest.mark.parametrize(
    "bad, reason",
    [
        ("budget", "job-materials: 3 new parents with 1 to 3 children each require 3 to 9"),
        ("eligibility", "market-parts: no eligible parts references"),
        ("deferred", "foreign key ('units',) has no row in unit_codes"),
        ("review", "Review and confirm relationship 'market-parts'"),
        ("rollback", "trigger side effects violated job-materials"),
    ],
)
def test_bundle_failure_leaves_no_output(repair_shop, tmp_path, bad, reason):
    path, environment, recipe_path, recipe = repair_shop
    original = path.read_bytes()
    entities = {e["table"]: e for e in recipe["entities"]}
    if bad == "budget":
        entities["materials"]["target_count"] = 3
    elif bad == "eligibility":
        entities["jobs"]["generators"]["market"] = {"kind": "choice", "values": ["north"]}
    elif bad == "deferred":
        entities["materials"]["generators"]["units"] = {"kind": "choice", "values": [0]}
    elif bad == "review":
        recipe["eligible_references"][0]["confirmed"] = False
    else:
        entities["jobs"]["generators"]["status"] = {"kind": "choice", "values": ["terminal"]}
    recipe["max_attempts"] = 2
    recipe_path.write_text(json.dumps(recipe))
    output = tmp_path / "builds"
    result = cli("build", environment, recipe_path, "--output", output, "--no-model", success=False)
    assert reason in result.stderr
    if bad == "rollback":
        assert "at parent 2" in result.stderr
    assert not output.exists() or not list(output.iterdir())
    assert path.read_bytes() == original
