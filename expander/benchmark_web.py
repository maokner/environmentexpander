"""Saved benchmark evidence and deterministic replay of actual model programs."""

import copy
import json
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse

from .benchmark import evaluate, upstream
from .benchmark_quality import order_signature, quality_report
from .database import connect
from .ptc.program import execute
from .retail_generation import validate_generated


def benchmark_router(directory):
    root = Path(directory).resolve()
    router = APIRouter(prefix="/api/benchmark")

    @router.get("/ptc-comparison")
    def ptc_comparison():
        directory = root / "ptc-comparison"
        if not (directory / "scenario.json").is_file():
            return {"available": False}
        conditions = {}
        for mode in ("direct", "ptc"):
            report = directory / mode / "report.json"
            progress = directory / mode / "progress.json"
            conditions[mode] = (
                {"status": "complete", **json.loads(report.read_text())}
                if report.is_file()
                else {"status": "running", **json.loads(progress.read_text())}
                if progress.is_file()
                else {"status": "pending"}
            )
        return {
            "available": True,
            "scenario": json.loads((directory / "scenario.json").read_text()),
            "conditions": conditions,
        }

    @router.post("/ptc-comparison/{mode}/replay")
    def replay_ptc(mode: str):
        if (
            mode not in {"direct", "ptc"}
            or not (root / "ptc-comparison" / mode / "report.json").is_file()
        ):
            raise HTTPException(404, "Recorded PTC comparison not available")
        from .retail_ptc import replay

        return replay(root / "ptc-comparison", mode)

    @router.get("/ptc-comparison/download/{filename}")
    def download_ptc(filename: str):
        files = {
            "scenario.json": "scenario.json",
            "initial.json": "initial.json",
            "policy.md": "policy.md",
            "direct-report.json": "direct/report.json",
            "ptc-report.json": "ptc/report.json",
        }
        if filename not in files:
            raise HTTPException(404, "Artifact not found")
        path = root / "ptc-comparison" / files[filename]
        if not path.is_file():
            raise HTTPException(404, "Artifact not available")
        return FileResponse(path, filename=filename)

    def read(filename):
        try:
            return json.loads((root / filename).read_text())
        except FileNotFoundError:
            raise HTTPException(404, "Benchmark case is not available yet") from None

    def previous_directory():
        previous = read("preparation.json").get("previous_version")
        if not previous:
            raise HTTPException(404, "No previous expansion version is linked")
        return Path(previous)

    def database_path(condition):
        return (
            previous_directory() / "expanded.sqlite"
            if condition == "previous"
            else root / f"{condition}.sqlite"
        )

    @router.get("")
    def overview():
        conditions = {}
        for name in ("original", "expanded"):
            if (root / name / "report.json").exists():
                conditions[name] = {"status": "complete", **read(f"{name}/report.json")}
            elif (root / name / "progress.json").exists():
                conditions[name] = {"status": "running", **read(f"{name}/progress.json")}
            else:
                conditions[name] = {"status": "pending"}
        return {
            "task": read("task.json"),
            "preparation": read("preparation.json"),
            "conditions": conditions,
        }

    @router.post("/{condition}/replay")
    def replay(condition: str):
        if condition not in {"original", "expanded"}:
            raise HTTPException(404, "Condition not found")
        report = read(f"{condition}/report.json")
        initial = read(f"{condition}.json")
        checkout = read("preparation.json")["checkout"]
        env = upstream(checkout)
        env.data = copy.deepcopy(initial)
        started = time.monotonic()
        actions, calls = [], []

        class Tools:
            def call(self, name, arguments):
                if name not in env.tools_map or name == "transfer_to_human_agents":
                    raise ValueError("Unsupported replay tool")
                raw = env.tools_map[name].invoke(data=env.data, **arguments)
                try:
                    output = json.loads(raw)
                except (json.JSONDecodeError, TypeError):
                    output = raw
                actions.append({"name": name, "kwargs": arguments})
                calls.append({"name": name, "arguments": arguments, "output": output})
                return output

        for entry in report["transcript"]:
            if entry["kind"] == "program":
                execute(entry["code"], Tools())
            elif entry["kind"] == "assistant":
                actions.append({"name": "respond", "kwargs": {"content": entry["content"]}})
        check = evaluate(checkout, initial, env.data, actions)
        return {
            "official_check": check,
            "matches_recorded_state": env.data == read(f"{condition}/final.json"),
            "tool_calls": calls,
            "execution_ms": round((time.monotonic() - started) * 1000, 3),
            "mode": "Saved program replay; user conversation retained, no new model calls",
        }

    @router.get("/quality")
    def quality():
        original, expanded = read("original.json"), read("expanded.json")
        report = quality_report(original, expanded)
        report["sqlite_integrity"] = {}
        report["sqlite_payload_matches_json"] = {}
        for label in ("original", "expanded"):
            data = read(f"{label}.json")
            with connect(root / f"{label}.sqlite", True) as db:
                report["sqlite_integrity"][label] = db.execute("PRAGMA integrity_check").fetchone()[
                    0
                ]
                report["sqlite_payload_matches_json"][label] = all(
                    {
                        row["id"]: json.loads(row["payload"])
                        for row in db.execute(f'SELECT * FROM "{table}"')
                    }
                    == rows
                    for table, rows in data.items()
                )
        if (root / "generation.json").is_file():
            report["generation"] = read("generation.json")
            if report["generation"].get("version", 1) >= 2:
                report["generation"]["validation"] = validate_generated(
                    original, expanded, report["generation"]
                )
        previous = (
            read("preparation.json").get("previous_version")
            if (root / "preparation.json").is_file()
            else None
        )
        if previous:
            path = Path(previous)
            report["previous_version"] = quality_report(
                json.loads((path / "original.json").read_text()),
                json.loads((path / "expanded.json").read_text()),
            )
        return report

    @router.get("/database/{condition}/{table}")
    def database(
        condition: str,
        table: str,
        origin: str = "all",
        q: str = Query(default="", max_length=200),
        offset: int = Query(default=0, ge=0),
        limit: int = Query(default=25, ge=1, le=100),
    ):
        if (
            condition not in {"original", "expanded", "previous"}
            or table not in {"users", "orders", "products"}
            or origin not in {"all", "original", "generated"}
        ):
            raise HTTPException(400, "Unknown database, table, or origin filter")
        original = read("original.json")[table]
        with connect(database_path(condition), True) as db:
            records = [
                {
                    "id": row["id"],
                    "origin": "original" if row["id"] in original else "generated",
                    "record": json.loads(row["payload"]),
                }
                for row in db.execute(
                    f'SELECT * FROM "{table}" WHERE instr(lower(id || payload),lower(?))>0 ORDER BY id',
                    (q,),
                )
                if origin == "all" or (row["id"] in original) == (origin == "original")
            ]
        return {
            "condition": condition,
            "table": table,
            "total": len(records),
            "offset": offset,
            "limit": limit,
            "rows": records[offset : offset + limit],
        }

    @router.get("/record/{condition}/{table}/{key}")
    def record(condition: str, table: str, key: str):
        if condition not in {"original", "expanded", "previous"} or table not in {
            "users",
            "orders",
            "products",
        }:
            raise HTTPException(400, "Unknown database or table")
        original = read("original.json")[table]
        with connect(database_path(condition), True) as db:
            row = db.execute(f'SELECT payload FROM "{table}" WHERE id=?', (key,)).fetchone()
        if row is None:
            raise HTTPException(404, "Record not found")
        value = json.loads(row[0])
        matches = []
        if table == "orders" and key not in original:
            signature = order_signature(value)
            matches = [
                {"id": k, "record": v}
                for k, v in original.items()
                if order_signature(v) == signature
            ]
        return {
            "id": key,
            "record": value,
            "origin": "original" if key in original else "generated",
            "original_record": original.get(key),
            "matches_original": key in original and value == original[key],
            "matching_original_order_templates": matches[:5],
            "matching_template_count": len(matches),
        }

    @router.get("/download/{filename}")
    def download(filename: str):
        if filename == "quality.json":
            return quality()
        if filename == "previous-expanded.sqlite":
            return FileResponse(previous_directory() / "expanded.sqlite", filename=filename)
        files = {
            "task.json",
            "preparation.json",
            "policy.md",
            "source-license.txt",
            "generation.json",
            "original.json",
            "expanded.json",
            "tools.json",
            "original.sqlite",
            "expanded.sqlite",
        }
        if filename in {"original-report.json", "expanded-report.json"}:
            path = root / filename.split("-")[0] / "report.json"
        elif filename in files:
            path = root / filename
        else:
            raise HTTPException(404, "Artifact not found")
        if not path.is_file():
            raise HTTPException(404, "Artifact not found")
        return FileResponse(path, filename=filename)

    return router
