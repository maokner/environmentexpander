"""Workbench API with explicit network host allowlisting. Long model/build operations run as observable jobs."""

import base64
import hashlib
import json
import os
import re
import shutil
import sqlite3
import threading
import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field

from . import demo
from .database import inspect
from .engine import build, dump
from .recipe import recommend, starter
from .rules import validate_references
from .spec import TEMPLATES, Model, Recipe


class ImportRequest(Model):
    database: str = Field(max_length=28_000_000)
    docs: str = Field(default="", max_length=200000)
    tools: dict | list = Field(default_factory=dict)


class RecommendRequest(Model):
    backend: str = "grok"


class BuildRequest(Model):
    recipe: Recipe
    allow_model: bool = True


def create_app(
    root=Path("runs/workbench"), allowed_hosts=(), backend="grok", ptc_run=None, benchmark_run=None
):
    if backend not in {"grok", "claude", "gateway"}:
        raise ValueError("Unsupported model backend")
    trusted_hosts = {"localhost", "127.0.0.1", "testserver", *allowed_hosts}
    root = Path(root).resolve()
    imports, outputs = root / "imports", root / "outputs"
    imports.mkdir(parents=True, exist_ok=True)
    outputs.mkdir(parents=True, exist_ok=True)
    app = FastAPI(title="EnvironmentExpander")
    jobs, lock = {}, threading.Lock()
    # The standalone deck has fixed inline assets. Authorize only their exact hashes.
    presentation = (Path(__file__).parent / "web" / "presentation.html").read_text()
    asset_hashes = {}
    for tag in ("style", "script"):
        blocks = re.findall(rf"<{tag}>(.*?)</{tag}>", presentation, re.DOTALL)
        asset_hashes[tag] = " ".join(
            "'sha256-" + base64.b64encode(hashlib.sha256(block.encode()).digest()).decode() + "'"
            for block in blocks
        )
    deck_policy = (
        f"default-src 'self'; style-src 'self' {asset_hashes['style']}; "
        f"script-src 'self' {asset_hashes['script']}; object-src 'none'; frame-ancestors 'none'"
    )

    @app.middleware("http")
    async def local_requests(request: Request, call_next):
        # Prevent hostile websites from driving local model calls or reading imports.
        origin = request.headers.get("origin")
        host = request.headers.get("host", "")
        if request.url.hostname not in trusted_hosts:
            return JSONResponse(
                {"detail": "Host not allowed. Add this address with --allow-host."}, status_code=403
            )
        if origin and origin not in {f"http://{host}", f"https://{host}"}:
            return JSONResponse(
                {"detail": "Cross-origin requests are not allowed"}, status_code=403
            )
        if int(request.headers.get("content-length", "0")) > 30_000_000:
            return JSONResponse(
                {"detail": "Import exceeds the 20 MB database limit"}, status_code=413
            )
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            deck_policy
            if request.url.path == "/presentation.html"
            else (
                "default-src 'self'; style-src 'self'; script-src 'self'; object-src 'none'; frame-ancestors 'none'"
            )
        )
        return response

    @app.exception_handler(ValueError)
    async def invalid(request, error):
        return JSONResponse({"detail": str(error)}, status_code=400)

    @app.exception_handler(sqlite3.Error)
    async def invalid_db(request, error):
        return JSONResponse({"detail": f"SQLite: {error}"}, status_code=400)

    def source(env_id):
        if not env_id.isalnum() or not (imports / env_id / "seed.sqlite").is_file():
            raise HTTPException(404, "Environment not found")
        return imports / env_id

    def start_job(work):
        job_id = uuid.uuid4().hex
        with lock:
            jobs[job_id] = {"status": "running"}

        def run():
            try:
                result = {"status": "complete", "result": work()}
            except Exception as exc:  # noqa: BLE001 - background jobs must expose failures to the client
                result = {"status": "failed", "error": str(exc)}
            with lock:
                jobs[job_id] = result

        threading.Thread(target=run, daemon=True).start()
        return {"job_id": job_id}

    @app.get("/api/templates")
    def templates():
        def available(name):
            if name == "gateway":
                return bool(
                    os.environ.get("EXPANDER_GATEWAY_API_KEY", "").strip()
                    and os.environ.get("EXPANDER_GATEWAY_BASE_URL", "").strip()
                )
            return bool(shutil.which(name))

        return {
            "templates": TEMPLATES,
            "backend": {"name": backend, "available": available(backend)},
            "backends": [
                {"name": name, "label": label, "available": available(name)}
                for name, label in (
                    ("grok", "Grok"),
                    ("claude", "Claude Code"),
                    ("gateway", "Gateway"),
                )
            ],
        }

    @app.post("/api/demo")
    def load_demo():
        directory = imports / uuid.uuid4().hex
        directory.mkdir()
        demo.create(directory / "seed.sqlite")
        schema = inspect(directory / "seed.sqlite")
        (directory / "docs.md").write_text(
            "Vehicles have positive daily rates. Booking end dates follow start dates.\n"
        )
        dump(directory / "tools.json", {"tools": []})
        return {
            "id": directory.name,
            "schema": schema,
            "recipe": demo.recipe(schema).model_copy(update={"backend": backend}).model_dump(),
        }

    @app.post("/api/import")
    def import_database(payload: ImportRequest):
        directory = imports / uuid.uuid4().hex
        directory.mkdir()
        try:
            try:
                data = base64.b64decode(payload.database, validate=True)
            except ValueError:
                raise ValueError("Invalid database encoding") from None
            if len(data) > 20_000_000:
                raise ValueError("Database exceeds 20 MB")
            (directory / "seed.sqlite").write_bytes(data)
            schema = inspect(directory / "seed.sqlite")
            (directory / "docs.md").write_text(payload.docs)
            dump(directory / "tools.json", payload.tools)
            return {
                "id": directory.name,
                "schema": schema,
                "recipe": starter(schema).model_copy(update={"backend": backend}).model_dump(),
            }
        except Exception:
            shutil.rmtree(directory)
            raise

    @app.get("/api/environments/{env_id}")
    def environment_metadata(env_id: str):
        source(env_id)
        return {"id": env_id}

    @app.post("/api/environments/{env_id}/recommend")
    def recommendations(env_id: str, payload: RecommendRequest):
        if payload.backend not in {"grok", "claude", "gateway"}:
            raise HTTPException(400, "Unsupported model backend")
        directory = source(env_id)
        return start_job(
            lambda: recommend(
                inspect(directory / "seed.sqlite"),
                (directory / "docs.md").read_text(),
                json.loads((directory / "tools.json").read_text()),
                directory,
                backend=payload.backend,
            ).model_dump()
        )

    @app.post("/api/environments/{env_id}/validate")
    def validate_recipe(env_id: str, recipe: Recipe):
        validate_references(recipe, inspect(source(env_id) / "seed.sqlite"))
        return recipe.model_dump()

    @app.post("/api/environments/{env_id}/build")
    def generation(env_id: str, payload: BuildRequest):
        directory = source(env_id)
        return start_job(lambda: build(directory, payload.recipe, outputs, payload.allow_model))

    @app.get("/api/jobs/{job_id}")
    def job(job_id: str):
        with lock:
            if job_id not in jobs:
                raise HTTPException(404, "Job not found")
            return dict(jobs[job_id])

    @app.get("/api/outputs/{output_id}/{filename}")
    def download(output_id: str, filename: str):
        if not output_id.isalnum() or filename not in {
            "environment.zip",
            "report.json",
            "recipe.json",
            "clean.sqlite",
            "messy.sqlite",
            "mess_manifest.json",
        }:
            raise HTTPException(404, "Artifact not found")
        path = outputs / output_id / filename
        if not (path.parent / "environment.zip").exists():
            raise HTTPException(404, "Output not complete")
        return FileResponse(path, filename=filename)

    from .benchmark_web import benchmark_router
    from .ptc.web import demo_router

    app.include_router(demo_router(ptc_run or Path("runs/ptc-live"), root / "ptc-runs"))
    app.include_router(benchmark_router(benchmark_run or Path("runs/benchmark-retail-114")))
    app.mount("/", StaticFiles(directory=Path(__file__).parent / "web", html=True), name="web")
    return app
