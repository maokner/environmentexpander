"""Publish and verify immutable candidate snapshots for the tau2 tool runtime."""

import hashlib
import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .tau_expansion import audit, components, customer_quality, digest

VERSION = "environmentexpander.snapshot/v1"
FILES = ("expanded.json", "policy.md", "tools.json", "report.json", "source-license.txt")


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def verify_checkout(checkout, revision):
    checkout = Path(checkout).resolve()
    actual = subprocess.check_output(
        ["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True
    ).strip()
    if actual != revision:
        raise ValueError("Upstream checkout revision differs from the snapshot")
    if subprocess.check_output(
        ["git", "-C", str(checkout), "status", "--porcelain", "--untracked-files=no"], text=True
    ).strip():
        raise ValueError("Upstream checkout has modified tracked files")
    return checkout


@dataclass(frozen=True)
class Snapshot:
    root: Path
    domain: str
    revision: str
    state: dict
    policy: str
    tools: list
    state_hash: str
    runtime_hash: str
    manifest_hash: str


def load_snapshot(root, checkout):
    root = Path(root).resolve()
    manifest_bytes = (root / "manifest.json").read_bytes()
    manifest = json.loads(manifest_bytes)
    if manifest.get("schema_version") != VERSION or manifest.get("domain") not in {
        "retail",
        "airline",
    }:
        raise ValueError("Unsupported environment snapshot")
    if set(manifest.get("files", {})) != set(FILES):
        raise ValueError("Snapshot artifact set must be explicit")
    artifacts = {}
    for name, expected in manifest["files"].items():
        path = root / name
        if path.is_symlink():
            raise ValueError(f"Snapshot artifact hash mismatch: {name}")
        artifacts[name] = path.read_bytes()
        if hashlib.sha256(artifacts[name]).hexdigest() != expected:
            raise ValueError(f"Snapshot artifact hash mismatch: {name}")
    verify_checkout(checkout, manifest["source_revision"])
    state = json.loads(artifacts["expanded.json"])
    if digest(state) != manifest["state_hash"]:
        raise ValueError("Snapshot state hash mismatch")
    report = json.loads(artifacts["report.json"])
    if (
        report["source_revision"] != manifest["source_revision"]
        or report["expanded_hash"] != manifest["state_hash"]
    ):
        raise ValueError("Snapshot report does not match its state or tools revision")
    return Snapshot(
        root,
        manifest["domain"],
        manifest["source_revision"],
        state,
        artifacts["policy.md"].decode(),
        json.loads(artifacts["tools.json"]),
        manifest["state_hash"],
        manifest["runtime_state_hash"],
        hashlib.sha256(manifest_bytes).hexdigest(),
    )


def publish(source, destination, checkout):
    """Independently validate a generated cohort and freeze its executable inputs.

    Candidate publication is not approval for solver evaluation or training.
    """
    source, destination = Path(source).resolve(), Path(destination).resolve()
    artifacts = {name: (source / name).read_bytes() for name in FILES}
    report = json.loads(artifacts["report.json"])
    domain = report["domain"]
    if domain not in {"retail", "airline"}:
        raise ValueError("Unsupported domain")
    checkout = verify_checkout(checkout, report["source_revision"])
    model, toolkit = components(domain, checkout)
    original = json.loads((source / "original.json").read_text())
    additions = json.loads((source / "additions.json").read_text())
    expanded = json.loads(artifacts["expanded.json"])
    pinned = json.loads((checkout / "data/tau2/domains" / domain / "db.json").read_text())
    if original != pinned or digest(original) != report["original_hash"]:
        raise ValueError("Generation source differs from the pinned upstream database")
    if digest(additions) != report["additions_hash"] or digest(expanded) != report["expanded_hash"]:
        raise ValueError("Generation artifact hashes differ from the report")
    from .tau_expansion import merge

    if merge(original, additions) != expanded:
        raise ValueError("Expanded state is not the declared additive expansion")
    checked = model.model_validate(expanded)
    result = audit(
        original,
        additions,
        domain,
        unique_baskets=report.get("unique_baskets", True),
        policy=report.get("audit_policy", "pilot"),
    )
    if report.get("style") == "seed":
        # Seed-style identities follow the seed's formats, which the varied-identity policy
        # rejects (the seed itself uses one placeholder domain and repeats full names).
        from .retail_generation import seed_format_mismatches

        if domain != "retail":
            raise ValueError("Seed-style identities are only defined for retail")
        mismatches = seed_format_mismatches(original, expanded, original)
        quality = {"passed": not any(mismatches.values()), "seed_format_mismatches": mismatches}
        if report.get("generation", {}).get("identities") == "reviewed real-world vocabulary":
            # Personal fields follow a reviewed real-world vocabulary instead of the seed's
            # placeholders: system identifiers keep the seed's formats, and names and
            # emails must be unique and never use a placeholder domain.
            from .retail_generation import PERSONAL_FORMATS
            from .retail_identity import PLACEHOLDER_DOMAINS, letters

            for field in PERSONAL_FORMATS:
                mismatches.pop(field)
            users = list(expanded["users"].values())
            new = [u for k, u in expanded["users"].items() if k not in original["users"]]
            names = [
                (letters(u["name"]["first_name"]), letters(u["name"]["last_name"])) for u in users
            ]
            seed_names = {
                (letters(u["name"]["first_name"]), letters(u["name"]["last_name"]))
                for u in original["users"].values()
            }
            emails = [u["email"].casefold() for u in users]
            quality = {
                "passed": not any(mismatches.values())
                and len(set(names) - seed_names) == len(new)
                and len(set(emails)) == len(emails)
                and not any(u["email"].rpartition("@")[2] in PLACEHOLDER_DOMAINS for u in new),
                "seed_format_mismatches": mismatches,
            }
    else:
        quality = customer_quality(original, additions)
    if not result["passed"] or not quality["passed"]:
        raise ValueError("Snapshot failed independent structural/customer validation")
    actual_tools = [tool.openai_schema for tool in toolkit(checked).get_tools().values()]
    if digest(actual_tools) != digest(json.loads(artifacts["tools.json"])):
        raise ValueError("Frozen tool schemas differ from the pinned implementation")
    if (
        artifacts["policy.md"]
        != (checkout / "data/tau2/domains" / domain / "policy.md").read_bytes()
    ):
        raise ValueError("Frozen policy differs from the pinned source")
    if artifacts["source-license.txt"] != (checkout / "LICENSE").read_bytes():
        raise ValueError("Frozen license differs from the pinned source")
    destination.mkdir(parents=True, exist_ok=False)
    try:
        for name in FILES:
            (destination / name).write_bytes(artifacts[name])
        manifest = {
            "schema_version": VERSION,
            "environment": f"tau2-{domain}-tools-v1",
            "domain": domain,
            "status": "candidate",
            "source_revision": report["source_revision"],
            "source_repository": report["source_repository"],
            "state_hash": digest(expanded),
            "runtime_state_hash": digest(checked.model_dump(mode="json")),
            "counts": {table: len(rows) for table, rows in expanded.items()},
            "counts_added": {table: len(rows) for table, rows in additions.items()},
            "validation": {
                "schema": True,
                "relationships_and_finances": True,
                "customer_quality": True,
            },
            "evaluation": "not_run",
            "training_ready": False,
            "files": {name: file_hash(destination / name) for name in FILES},
        }
        (destination / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        load_snapshot(destination, checkout)
    except Exception:
        shutil.rmtree(destination)
        raise
    return manifest
