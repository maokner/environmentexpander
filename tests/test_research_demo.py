"""The public demo executes only fixed controls and never mutates source artifacts."""

import json
import runpy
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
MODULE = runpy.run_path(str(ROOT / "demos/hans-update/serve.py"))
HEADERS = {"X-Demo-Action": "1"}


@pytest.fixture
def client():
    source = ROOT / "runs/deepseek-envs-20261113-001"
    if not source.exists():
        pytest.skip("Frozen local generation pilot required for demo integration checks")
    with TestClient(MODULE["create_app"](source)) as value:
        yield value


@pytest.mark.parametrize("domain", ["retail", "airline"])
@pytest.mark.parametrize("fault", ["none", "payment", "link", "source"])
def test_real_data_checks_reject_faults_without_mutating_files(client, domain, fault):
    root = ROOT / "runs/deepseek-envs-20261113-001" / domain
    before = {
        name: (root / name).read_bytes()
        for name in ("original.json", "additions.json", "expanded.json")
    }
    response = client.post(
        "/api/checks/data", json={"domain": domain, "fault": fault}, headers=HEADERS
    )
    assert response.status_code == 200
    assert response.json()["passed"] is (fault == "none")
    assert all((root / name).read_bytes() == content for name, content in before.items())


def test_check_endpoints_require_same_origin_header_and_reject_arbitrary_code(client):
    assert client.post("/api/checks/interpreter", json={"control": "valid"}).status_code == 403
    assert (
        client.post(
            "/api/checks/interpreter",
            json={"control": "valid"},
            headers={**HEADERS, "Origin": "https://other.example"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/checks/interpreter",
            json={"control": "valid", "code": "import os"},
            headers=HEADERS,
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/checks/interpreter", content=iter([b"x" * 3000]), headers=HEADERS
        ).status_code
        == 413
    )
    assert client.get("/api/documents/secrets").status_code == 404
    assert client.get("/api/download/retail/secret.env").status_code == 404
    assert client.get("/health").json()["model_calls_enabled"] is False


@pytest.mark.parametrize(
    "control", ["unreviewed", "replay", "changed_policy", "leakage", "paired_modes"]
)
def test_admission_controls_exercise_real_contract_helpers(client, control):
    result = client.post("/api/checks/admission", json={"control": control}, headers=HEADERS).json()
    assert result["accepted"] is (control == "paired_modes")
    assert "synthetic" in result["fixture"]


@pytest.mark.parametrize("control", ["valid", "import", "loop", "method", "budget"])
def test_interpreter_controls_use_fixed_bounded_programs(client, control):
    result = client.post(
        "/api/checks/interpreter", json={"control": control}, headers=HEADERS
    ).json()
    assert result["blocked"] is (control != "valid")


def test_paired_real_tool_rollout_preserves_state_and_negative_controls(client):
    if not (ROOT / "runs/tau-bench-upstream").exists():
        pytest.skip("Pinned original tools required")
    result = client.post("/api/checks/rollout", json={"mode": "paired"}, headers=HEADERS).json()
    assert result["same_initial"] and result["same_final"]
    assert (
        result["direct"]["result"]["underlying_tool_calls"]
        == result["ptc"]["result"]["underlying_tool_calls"]
    )
    for mode in ("direct", "ptc"):
        assert result[mode]["result"]["reward"] == 1
        assert result[mode]["input_file_unchanged"] and result[mode]["reset_restores_initial"]
    for control in ("forged", "unauthorized"):
        rejected = client.post(
            "/api/checks/rollout", json={"mode": "ptc", "control": control}, headers=HEADERS
        ).json()
        assert rejected["result"]["reward"] == 0
        assert rejected["changes"] == []


def test_public_overview_and_profile_have_no_credentials(client):
    overview = client.get("/api/overview").json()
    assert overview["generation_target_customers_per_domain"] == 1000
    assert "source_checkout" not in json.dumps(overview)
    profile = client.get("/api/sandbox-profile").json()
    assert not profile["launched"]
    assert "--network=none" in profile["argv"]


def test_modified_expanded_addition_is_rejected_even_when_original_is_preserved(tmp_path):
    source = ROOT / "runs/deepseek-envs-20261113-001/retail"
    if not source.exists():
        pytest.skip("Frozen pilot required")
    root = tmp_path / "retail"
    shutil.copytree(source, root)
    additions = json.loads((root / "additions.json").read_text())
    expanded = json.loads((root / "expanded.json").read_text())
    order_id = next(iter(additions["orders"]))
    expanded["orders"][order_id]["address"]["city"] = "Changed city"
    (root / "expanded.json").write_text(json.dumps(expanded))
    with TestClient(MODULE["create_app"](tmp_path)) as client:
        result = client.post("/api/checks/data", json={"domain": "retail"}, headers=HEADERS).json()
    assert result["original_records_preserved"]
    assert not result["passed"]
    assert not result["expanded_matches_additive_merge"]


@pytest.mark.parametrize("domain", ["retail", "airline"])
def test_customer_presentation_uses_varied_emails_without_rewriting_evidence(client, domain):
    path = ROOT / "runs/deepseek-envs-20261113-001" / domain / "additions.json"
    before = path.read_bytes()
    response = client.get(f"/api/environments/{domain}").json()
    users = response["additions"]["users"].values()
    assert all("example." not in u["email"] for u in users)
    assert len({u["email"].split("@")[1] for u in users}) > 1
    assert "Frozen generation evidence" in response["email_presentation"]
    assert path.read_bytes() == before
