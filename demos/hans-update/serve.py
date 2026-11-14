"""Local demo server. Exposes fixed checks and allowlisted artifacts, never model calls."""

import argparse
import hashlib
import json
import sys
import threading
from collections import Counter
from pathlib import Path
from typing import Literal

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from expander.customer_identity import presentation_customers
from expander.spec import Model
from expander.tau_expansion import audit, merge
from training.demo import admission, interpreter, rollout, sandbox_profile

DOCUMENTS = {
    "framework": "docs/training/decision.md",
    "interfaces": "docs/training/benchmark-interfaces.md",
    "contract": "docs/training/episode-contract-v1.md",
    "validation": "docs/training/validation.md",
    "adapter": "training/retail_adapter.py",
    "sandbox": "training/sandbox.py",
    "admission": "training/contract.py",
    "config": "training/configs/pilot.json",
    "generator": "expander/tau_expansion.py",
    "gateway": "expander/gateway.py",
    "tests": "training/tests/test_integration.py",
}


class CheckRequest(Model):
    domain: Literal["retail", "airline"] = "retail"
    fault: Literal["none", "payment", "link", "source"] = "none"


class RolloutRequest(Model):
    mode: Literal["direct", "ptc", "paired"] = "ptc"
    control: Literal["success", "forged", "unauthorized"] = "success"


class GateRequest(Model):
    control: Literal["unreviewed", "replay", "changed_policy", "leakage", "paired_modes"]


class InterpreterRequest(Model):
    control: Literal["valid", "import", "loop", "method", "budget"]


def create_app(source=None):
    source = Path(source or ROOT / "runs/deepseek-envs-20261113-1000").resolve()
    pilot = ROOT / "runs/deepseek-envs-20261113-001"
    scenario = ROOT / "runs/benchmark-retail-114-v3-diverse/ptc-comparison"
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["localhost", "127.0.0.1", "testserver", "test.matusha.xyz"],
    )
    app.add_middleware(GZipMiddleware, minimum_size=1000)
    worker_slots = threading.BoundedSemaphore(2)

    @app.middleware("http")
    async def safe_checks(request: Request, call_next):
        if request.method == "POST":
            origin = request.headers.get("origin")
            if request.headers.get("x-demo-action") != "1" or (
                origin and origin != f"{request.url.scheme}://{request.headers.get('host')}"
            ):
                return JSONResponse({"detail": "Same-origin demo action required"}, status_code=403)
            try:
                length = int(request.headers.get("content-length", "0"))
            except ValueError:
                return JSONResponse({"detail": "Invalid request length"}, status_code=400)
            if length < 0 or length > 2048:
                return JSONResponse({"detail": "Request too large"}, status_code=413)
            chunks, received = [], 0
            async for chunk in request.stream():
                received += len(chunk)
                if received > 2048:
                    return JSONResponse({"detail": "Request too large"}, status_code=413)
                chunks.append(chunk)
            request._body = b"".join(chunks)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Cache-Control"] = "no-store"
        return response

    def read(path):
        return json.loads(path.read_text())

    def completed(domain):
        path = source / domain
        return path if (path / "report.json").exists() else pilot / domain

    def bundle_available():
        metadata = Path(__file__).parent / "dist/bundle.json"
        manifest = source / "manifest.json"
        archive = Path(__file__).parent / "dist/frozen-evidence.zip"
        return (
            metadata.exists()
            and manifest.exists()
            and archive.exists()
            and read(metadata)["manifest_sha256"]
            == hashlib.sha256(manifest.read_bytes()).hexdigest()
        )

    @app.get("/api/overview")
    def overview():
        domains = {}
        for domain in ("retail", "airline"):
            path = completed(domain)
            progress = source / domain / "progress.json"
            domains[domain] = {
                "report": read(path / "report.json"),
                "progress": read(progress) if progress.exists() else None,
                "is_scaled": path == source / domain,
            }
            domains[domain]["report"].pop("source_checkout", None)
        rental = read(ROOT / "runs/gateway-pilot-20261113-001/report.json")
        rental["dataset"].pop("expansion_directory", None)
        return {
            "domains": domains,
            "gateway_pilot": rental,
            "training_config": read(ROOT / DOCUMENTS["config"]),
            "documents": DOCUMENTS,
            "hosting": "Local Python server through test.matusha.xyz",
            "generation_target_customers_per_domain": 1000,
            "bundle_available": bundle_available(),
        }

    @app.get("/api/environments/{domain}")
    def environment(domain: Literal["retail", "airline"]):
        path = completed(domain)
        additions = read(path / "additions.json")
        original = read(path / "original.json")
        table = "orders" if domain == "retail" else "reservations"
        records = additions[table]
        return {
            "additions": presentation_customers(additions),
            "email_presentation": "Fictional demo emails use varied providers and formats. Frozen generation evidence retains its original emails.",
            "report": {
                k: v for k, v in read(path / "report.json").items() if k != "source_checkout"
            },
            "tasks": read(path / "tasks.json"),
            "catalog": original.get("products", {}),
            "status_distribution": dict(
                Counter(r.get("status") or r.get("cabin", "active") for r in records.values())
            ),
            "is_scaled": path == source / domain,
        }

    @app.post("/api/checks/data")
    def check_data(payload: CheckRequest):
        path = completed(payload.domain)
        original, additions, expanded = (
            read(path / f"{name}.json") for name in ("original", "additions", "expanded")
        )
        table = "orders" if payload.domain == "retail" else "reservations"
        if payload.fault == "payment":
            next(iter(additions[table].values()))["payment_history"][0]["amount"] -= 1
        elif payload.fault == "link":
            next(iter(additions["users"].values()))[table] = []
        elif payload.fault == "source":
            next(iter(expanded["users"].values()))["email"] = "changed@example.invalid"
        try:
            result = audit(original, additions, payload.domain)
        except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
            result = {"passed": False, "errors": [str(exc)]}
        preserved = all(
            expanded[t].get(key) == row for t, rows in original.items() for key, row in rows.items()
        )
        if not preserved:
            result["errors"].append("Original source record was changed")
            result["passed"] = False
        matches = merge(original, additions) == expanded
        if not matches:
            result["errors"].append("Expanded state differs from original + additions")
            result["passed"] = False
        return {
            **result,
            "original_records_preserved": preserved,
            "expanded_matches_additive_merge": matches,
            "validator": "expander.tau_expansion.audit",
            "input": "temporary copy" if payload.fault != "none" else "frozen generated records",
        }

    @app.post("/api/checks/rollout")
    def check_rollout(payload: RolloutRequest):
        if not worker_slots.acquire(blocking=False):
            raise HTTPException(429, "Two demo checks are running; try again shortly")
        try:
            if payload.mode == "paired":
                direct = rollout(scenario, "direct", payload.control)
                ptc = rollout(scenario, "ptc", payload.control)
                return {
                    "direct": direct,
                    "ptc": ptc,
                    "same_initial": direct["initial_hash"] == ptc["initial_hash"],
                    "same_final": direct["final_hash"] == ptc["final_hash"],
                }
            return rollout(scenario, payload.mode, payload.control)
        finally:
            worker_slots.release()

    @app.post("/api/checks/admission")
    def check_admission(payload: GateRequest):
        return admission(payload.control)

    @app.post("/api/checks/interpreter")
    def check_interpreter(payload: InterpreterRequest):
        return interpreter(payload.control)

    @app.get("/api/sandbox-profile")
    def profile():
        return sandbox_profile()

    @app.get("/api/gateway-pilot")
    def gateway_pilot():
        path = ROOT / "runs/gateway-pilot-20261113-001/trajectories.jsonl"
        return {
            "trajectories": [json.loads(line) for line in path.read_text().splitlines()],
            "provenance": "Recorded deepseek-flash programs from November 13; deterministically expanded rental environment; rendered final responses.",
        }

    @app.get("/api/documents/{name}")
    def document(name: str):
        if name not in DOCUMENTS:
            raise HTTPException(404, "Document not available")
        return {"path": DOCUMENTS[name], "content": (ROOT / DOCUMENTS[name]).read_text()}

    @app.get("/api/download/{domain}/{name}")
    def download(domain: Literal["retail", "airline"], name: str):
        allowed = {
            "additions.json",
            "report.json",
            "original.json",
            "expanded.json",
            "tasks.json",
            "tools.json",
            "policy.md",
            "source-license.txt",
        }
        if name not in allowed:
            raise HTTPException(404, "Artifact not available")
        return FileResponse(completed(domain) / name, filename=f"{domain}-{name}")

    @app.get("/api/download-bundle")
    def download_bundle():
        if not bundle_available():
            raise HTTPException(404, "Matching completed evidence bundle is not packaged yet")
        return FileResponse(
            Path(__file__).parent / "dist/frozen-evidence.zip",
            filename="environmentexpander-frozen-evidence.zip",
        )

    @app.get("/health")
    def health():
        return {"status": "ok", "hosting": "local", "model_calls_enabled": False}

    @app.get("/")
    def index():
        return FileResponse(Path(__file__).parent / "src/index.html")

    @app.get("/assets/{name}")
    def asset(name: Literal["app.js", "style.css"]):
        return FileResponse(Path(__file__).parent / "src" / name)

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--port", type=int, default=8767)
    args = parser.parse_args()
    uvicorn.run(
        create_app(args.source),
        host="127.0.0.1",
        port=args.port,
        proxy_headers=True,
        forwarded_allow_ips="127.0.0.1",
    )
