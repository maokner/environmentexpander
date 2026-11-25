"""Curate release files, verify all seed rows, and produce a credential-free manifest."""

import hashlib
import importlib.metadata
import json
import shutil
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / "runs/release-20261118"
OUT = RUN / "upload"


def save(p, value):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(value, indent=2) + "\n")


def copy(source, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, dest)


def main():
    OUT.mkdir(exist_ok=True)
    for name in [
        "original.json",
        "additions.json",
        "expanded.json",
        "report.json",
        "tools.json",
        "policy.md",
        "source-license.txt",
        "name-vocabulary.json",
        "coverage.json",
        "distribution-quality.json",
        "sample-20.json",
        "native-verification.json",
        "adapter-validation.json",
        "retail.sqlite",
    ]:
        copy(RUN / "retail" / name, OUT / "retail" / name)
    shutil.copytree(RUN / "retail/snapshot", OUT / "retail/snapshot", dirs_exist_ok=True)
    copy(RUN / "python-tools/retail_python/tools.py", OUT / "retail/tools.py")
    integrity = {}
    receipts = json.loads((RUN / "projections/verification.json").read_text())
    fixtures = ROOT / "runs/dataset-audit-IMGuNesM"
    source_names = {
        "chinook": "chinook.sqlite",
        "telecom": "telecom-minimal.sqlite",
        "banking": "bank-ownership-projection.sqlite",
    }
    for domain, receipt in receipts.items():
        build = Path(receipt["build"])
        copy(build, OUT / domain / "dataset.sqlite")
        copy(fixtures / source_names[domain], OUT / "inputs" / source_names[domain])
        env = RUN / "projections" / domain / "environment"
        copy(env / "recipe.json", OUT / domain / "recipe.json")
        for name in ["report.json", "calls.jsonl"]:
            if (build.parent / name).exists():
                copy(build.parent / name, OUT / domain / name)
        with sqlite3.connect(build) as db, sqlite3.connect(fixtures / source_names[domain]) as seed:
            assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
            fields = {}
            samples = {}
            for (table,) in seed.execute(
                "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ):
                quoted = '"' + table.replace('"', '""') + '"'
                old = seed.execute(f"SELECT * FROM {quoted}").fetchall()
                current = set(db.execute(f"SELECT * FROM {quoted}"))
                assert all(row in current for row in old), (domain, table, "seed modified")
                fields[table] = [
                    {
                        "field": r[1],
                        "type": r[2],
                        "non_null": db.execute(
                            'SELECT count("' + r[1].replace('"', '""') + '") FROM ' + quoted
                        ).fetchone()[0],
                    }
                    for r in db.execute(f"PRAGMA table_info({quoted})")
                ]
                samples[table] = db.execute(f"SELECT * FROM {quoted} LIMIT 5").fetchall()
            integrity[domain] = {
                "integrity_check": "ok",
                "foreign_key_errors": 0,
                "all_seed_rows_preserved": True,
                "fields": fields,
                "seed": json.loads((env / "recipe.json").read_text())["seed"],
            }
            save(OUT / domain / "sample.json", samples)
        receipt["build"] = f"{domain}/dataset.sqlite"
    save(OUT / "receipts/projections.json", receipts)
    save(OUT / "receipts/independent-integrity.json", integrity)
    shutil.copytree(RUN / "comparison", OUT / "comparison", dirs_exist_ok=True)
    for source in (ROOT / "expander").rglob("*.py"):
        copy(source, OUT / source.relative_to(ROOT))
    for name in [
        "release_20261118.py",
        "compare_retail_release.py",
        "verify_sqlite_bundles.py",
        "package_release_20261118.py",
        "validate_python_adapter.py",
        "publish_release_20261118.py",
        "update_release_presentation.py",
    ]:
        copy(ROOT / "scripts" / name, OUT / "scripts" / name)
    copy(ROOT / "pyproject.toml", OUT / "pyproject.toml")
    copy(ROOT / "runs/tau2-upstream/LICENSE", OUT / "licenses/tau2-MIT.txt")
    copy(RUN / "chinook-LICENSE.md", OUT / "licenses/chinook-MIT.md")
    copy(
        ROOT / "runs/tau2-upstream/data/tau2/domains/retail/db.json",
        OUT / "inputs/retail-original.json",
    )
    save(
        OUT / "receipts/runtime.json",
        {
            "python": __import__("sys").version,
            "packages": {
                d.metadata["Name"]: d.version
                for d in importlib.metadata.distributions()
                if d.metadata["Name"]
            },
        },
    )
    # Manifest binds only curated artifacts. Never copy .env, gateway headers or credentials.
    files = {
        str(p.relative_to(OUT)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(OUT.rglob("*"))
        if p.is_file() and p.name != "manifest.json"
    }
    save(
        OUT / "manifest.json",
        {
            "date": "2026-11-18",
            "files": files,
            "source_revision": json.loads((OUT / "retail/report.json").read_text())[
                "source_revision"
            ],
            "status": "validated candidate; solver evaluation and training not run",
        },
    )
    print(
        json.dumps(
            {
                "files": len(files),
                "bytes": sum(p.stat().st_size for p in OUT.rglob("*") if p.is_file()),
            }
        )
    )


if __name__ == "__main__":
    main()
