"""Local demo API: replay saved programs against isolated database copies."""

import json
import sqlite3
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from ..database import backup, connect
from ..engine import dump
from .demo import verify
from .program import execute
from .tools import RentalTools


def demo_router(run_directory, output_directory):
    router = APIRouter(prefix="/api/ptc")
    source = Path(run_directory).resolve()
    outputs = Path(output_directory).resolve()

    def load():
        try:
            report = json.loads((source / "report.json").read_text())
            tasks = json.loads((source / "tasks.json").read_text())
            programs = json.loads((source / "programs.json").read_text())
        except FileNotFoundError:
            raise HTTPException(
                404, "No saved PTC run. Start with --ptc-run pointing to a completed ptc-demo run."
            ) from None
        if not (source / "environment.sqlite").is_file():
            raise HTTPException(404, "Saved environment is missing")
        return report, tasks, programs

    @router.get("")
    def overview():
        report, tasks, programs = load()
        return {"report": report, "tasks": tasks, "programs": programs}

    @router.get("/data")
    def data():
        load()
        with connect(source / "environment.sqlite", True) as db:
            return {
                table: [
                    dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY id LIMIT 500")
                ]
                for table in ("vehicles", "bookings")
            }

    @router.post("/tasks/{task_id}/run")
    def run_task(task_id: str):
        report, tasks, programs = load()
        task = next((t for t in tasks if t["id"] == task_id), None)
        if task is None or task_id not in programs:
            raise HTTPException(404, "Task not found")
        directory = outputs / uuid.uuid4().hex
        directory.mkdir(parents=True)
        baseline = source / "environment.sqlite"
        case_db = directory / "environment.sqlite"
        backup(baseline, case_db)
        tools = RentalTools(case_db)
        result, error = None, None
        try:
            result = execute(programs[task_id], tools)
        except (ValueError, TypeError, KeyError, IndexError, SyntaxError, sqlite3.Error) as exc:
            error = f"{type(exc).__name__}: {exc}"
        check = verify(baseline, case_db, task, result, tools.trace)
        check["noop_rejected"] = not verify(baseline, baseline, task, None, [])["passed"]
        if error or not check["noop_rejected"]:
            check["passed"] = False
            check["errors"].append(error or "No-op control passed")
        booking = None
        if check["passed"] and result["status"] == "booked":
            with connect(case_db, True) as db:
                booking = dict(
                    db.execute(
                        "SELECT * FROM bookings WHERE id=?", (result["booking_id"],)
                    ).fetchone()
                )
        trajectory = {
            "run_id": directory.name,
            "task": task,
            "code": programs[task_id],
            "origin": "scripted" if report["mode"] == "scripted" else "saved_model",
            "backend": report["backend"],
            "tool_calls": tools.trace,
            "result": result,
            "verification": check,
            "persisted_booking": booking,
        }
        dump(directory / "trajectory.json", trajectory)
        return trajectory

    @router.get("/download/{filename}")
    def download(filename: str):
        load()
        if filename not in {
            "environment.sqlite",
            "training-candidates.jsonl",
            "trajectories.jsonl",
            "report.json",
        }:
            raise HTTPException(404, "Artifact not found")
        path = source / filename
        if not path.is_file():
            raise HTTPException(404, "Artifact not found")
        return FileResponse(path, filename=filename)

    return router
