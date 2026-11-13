"""Small fail-closed manifest validator, using only the Python standard library."""

import hashlib
import json
from pathlib import Path

VERSION = "environmentexpander.episode/v1"
ARTIFACTS = {"initial", "scenario", "tools", "policy", "verifier"}


def validate_manifest(row, bundle_root):
    """Check the minimum retail-v1 envelope and every declared artifact hash."""
    if row.get("schema_version") != VERSION or row.get("environment") != "retail-ptc-v1":
        raise ValueError("unsupported contract or environment")
    for key in (
        "task_id",
        "lineage_id",
        "generator_revision",
        "tool_revision",
        "verifier_revision",
    ):
        if not isinstance(row.get(key), str) or not row[key].strip():
            raise ValueError(f"missing {key}")
    if row.get("split") not in {"train", "dev", "test"}:
        raise ValueError("invalid split")
    if type(row.get("seed")) is not int:
        raise ValueError("seed must be an integer")
    if row.get("mode") not in {"direct", "ptc"}:
        raise ValueError("invalid mode")
    if set(row.get("artifacts", {})) != ARTIFACTS:
        raise ValueError("artifact set must be explicit")
    root = Path(bundle_root).resolve()
    for artifact in row["artifacts"].values():
        relative = Path(artifact["path"])
        path = (root / relative).resolve()
        if relative.is_absolute() or not path.is_relative_to(root):
            raise ValueError("artifact escapes bundle")
        if hashlib.sha256(path.read_bytes()).hexdigest() != artifact["sha256"]:
            raise ValueError("artifact hash mismatch")
    return row


def validate_splits(rows):
    """Group identities and paraphrases by lineage before producing trajectories."""
    seen, tasks, initial_states = {}, set(), {}
    for row in rows:
        key = (row["task_id"], row["mode"])
        if key in tasks:
            raise ValueError("duplicate task/mode")
        tasks.add(key)
        for value, index in (
            (row["lineage_id"], seen),
            (row["artifacts"]["initial"]["sha256"], initial_states),
        ):
            if value in index and index[value] != row["split"]:
                raise ValueError("cross-split lineage or initial-state leakage")
            index[value] = row["split"]


def bundle_digest(row):
    """Bind review to executable inputs and declared code revisions."""
    content = {
        key: row[key]
        for key in (
            "schema_version",
            "environment",
            "task_id",
            "lineage_id",
            "split",
            "seed",
            "generator_revision",
            "tool_revision",
            "verifier_revision",
            "artifacts",
        )
    }
    return hashlib.sha256(
        json.dumps(content, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def require_training_evidence(row):
    """Fail closed until review and separate fresh-solver evidence match the state.

    This checks recorded assertions, not reviewer identity or solver correctness.
    A trusted publisher must supply the evidence; generator output cannot set it.
    """
    digest = row["artifacts"]["initial"]["sha256"]
    bundle = bundle_digest(row)
    review = row.get("review", {})
    if (
        review.get("status") != "approved"
        or review.get("reviewer") != "Matt"
        or review.get("initial_sha256") != digest
        or review.get("bundle_sha256") != bundle
        or not review.get("evidence_uri")
    ):
        raise ValueError("Matt's review of this snapshot is required")
    check = row.get("fresh_solver_check", {})
    if (
        check.get("status") != "passed"
        or check.get("initial_sha256") != digest
        or check.get("bundle_sha256") != bundle
        or check.get("review_evidence_uri") != review["evidence_uri"]
        or check.get("kind") != "fresh_reference_model"
        or not check.get("trace_uri")
    ):
        raise ValueError("separate post-review fresh solver evidence is required")
