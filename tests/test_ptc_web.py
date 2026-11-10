import hashlib
import json

import pytest
from fastapi.testclient import TestClient

from expander.ptc.demo import run
from expander.server import create_app


@pytest.fixture
def demo_client(tmp_path):
    saved = tmp_path / "saved"
    run(saved, scripted=True)
    app = create_app(tmp_path / "web", ptc_run=saved)
    with TestClient(app) as client:
        yield client, saved


def test_web_demo_reexecutes_isolated_tasks_and_downloads(demo_client):
    client, saved = demo_client
    digest = hashlib.sha256((saved / "environment.sqlite").read_bytes()).hexdigest()
    assert client.get("/ptc.html").status_code == 200
    assert client.get("/ptc.js").status_code == 200
    info = client.get("/api/ptc").json()
    assert len(info["tasks"]) == 6 and info["report"]["mode"] == "scripted"
    for task in info["tasks"]:
        response = client.post(f"/api/ptc/tasks/{task['id']}/run")
        assert response.status_code == 200
        trace = response.json()
        assert trace["verification"]["passed"]
        assert trace["verification"]["noop_rejected"]
        assert trace["origin"] == "scripted"
        if trace["result"]["status"] == "booked":
            assert trace["persisted_booking"]["id"] == trace["result"]["booking_id"] == 101
        else:
            assert trace["persisted_booking"] is None
    assert client.post("/api/ptc/tasks/rental-1/run").json()["result"]["booking_id"] == 101
    assert hashlib.sha256((saved / "environment.sqlite").read_bytes()).hexdigest() == digest
    data = client.get("/api/ptc/data").json()
    assert len(data["vehicles"]) == 200 and len(data["bookings"]) == 100
    assert (
        client.get("/api/ptc/download/environment.sqlite").content
        == (saved / "environment.sqlite").read_bytes()
    )
    assert client.post("/api/ptc/tasks/unknown/run").status_code == 404
    assert client.get("/api/ptc/download/programs.json").status_code == 404
    assert (
        client.post(
            "/api/ptc/tasks/rental-1/run", headers={"Origin": "https://untrusted.example"}
        ).status_code
        == 403
    )


def test_web_demo_reports_program_failures(demo_client):
    client, saved = demo_client
    programs = json.loads((saved / "programs.json").read_text())
    programs["rental-1"] = "import os"
    (saved / "programs.json").write_text(json.dumps(programs))
    trace = client.post("/api/ptc/tasks/rental-1/run").json()
    assert not trace["verification"]["passed"]
    assert any("Unsupported statement" in error for error in trace["verification"]["errors"])


def test_web_demo_missing_run_is_actionable(tmp_path):
    with TestClient(create_app(tmp_path / "web", ptc_run=tmp_path / "missing")) as client:
        response = client.get("/api/ptc")
        assert response.status_code == 404
        assert "--ptc-run" in response.json()["detail"]
