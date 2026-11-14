"""A resumed run retains interrupted attempts without changing generated records."""

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from expander.tau_batch import freeze


def test_freeze_records_interruption_and_binds_every_artifact(tmp_path):
    repository = Path(__file__).resolve().parents[1]
    source = repository / "runs/deepseek-envs-20261113-001"
    checkout = repository / "runs/tau2-upstream"
    if not source.exists() or not checkout.exists():
        pytest.skip("Frozen pilot and pinned source required for freeze integration check")
    root = tmp_path / "copy"
    shutil.copytree(source, root)
    snapshots = {
        domain: (root / domain / "expanded.json").read_bytes() for domain in ("retail", "airline")
    }
    (root / "retail/batch-99-attempt-00").mkdir()
    freeze(root, checkout)
    report = json.loads((root / "retail/report.json").read_text())
    interrupted = [attempt for attempt in report["attempts"] if attempt["batch"] == 99]
    assert len(interrupted) == 1
    assert interrupted[0]["interrupted"] and not interrupted[0]["passed"]
    assert "Interrupted requests" in report["recorded_usage_scope"]
    assert all(
        (root / domain / "expanded.json").read_bytes() == content
        for domain, content in snapshots.items()
    )
    manifest = json.loads((root / "manifest.json").read_text())
    for name, digest in manifest["files"].items():
        assert hashlib.sha256((root / name).read_bytes()).hexdigest() == digest
