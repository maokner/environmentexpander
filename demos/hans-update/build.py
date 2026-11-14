"""Package a completed frozen run for the locally hosted research demo."""

import argparse
import hashlib
import json
import sys
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from expander.tau_expansion import audit, digest, merge


def build(source, output):
    manifest = json.loads((source / "manifest.json").read_text())
    if manifest["status"] != "awaiting_human_review":
        raise ValueError("Only complete, validated runs can be packaged")
    for name, expected in manifest["files"].items():
        path = (source / name).resolve()
        if not path.is_relative_to(source.resolve()):
            raise ValueError("Manifest path escapes source")
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"Artifact changed: {name}")
    for domain in ("retail", "airline"):
        root = source / domain
        values = {
            name: json.loads((root / f"{name}.json").read_text())
            for name in ("original", "additions", "expanded", "report", "tasks")
        }
        original, additions, expanded, report = (
            values[name] for name in ("original", "additions", "expanded", "report")
        )
        if merge(original, additions) != expanded:
            raise ValueError("Expanded state differs from original + additions")
        validation = audit(original, additions, domain)
        if not validation["passed"]:
            raise ValueError(validation["errors"])
        for name in ("original", "additions", "expanded", "tasks"):
            if digest(values[name]) != report[name + "_hash"]:
                raise ValueError(f"{domain} {name} state digest changed")
    output.mkdir(parents=True, exist_ok=True)
    repository = Path(__file__).resolve().parents[2]
    baselines = {}
    for name in (
        "report.json",
        "trajectories.jsonl",
        "programs.json",
        "tasks.json",
        "dataset.json",
        "environment.sqlite",
    ):
        baselines[f"gateway-pilot-20261113-001/{name}"] = (
            repository / "runs/gateway-pilot-20261113-001" / name
        )
    for name in (
        "initial.json",
        "scenario.json",
        "policy.md",
        "tools.json",
        "direct/report.json",
        "ptc/report.json",
    ):
        baselines[f"benchmark-retail-114-v3-diverse/ptc-comparison/{name}"] = (
            repository / "runs/benchmark-retail-114-v3-diverse/ptc-comparison" / name
        )
    baselines["benchmark-retail-114-v3-diverse/source-license.txt"] = (
        repository / "runs/benchmark-retail-114-v3-diverse/source-license.txt"
    )
    baseline_manifest = {
        name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in baselines.items()
    }
    with ZipFile(output / "frozen-evidence.zip", "w", ZIP_DEFLATED) as archive:
        for name in sorted(manifest["files"]):
            archive.write(source / name, name)
        archive.write(source / "manifest.json", "manifest.json")
        for name, path in baselines.items():
            archive.write(path, "demo-baselines/" + name)
        archive.writestr(
            "demo-baselines/manifest.json", json.dumps(baseline_manifest, indent=2) + "\n"
        )
    (output / "bundle.json").write_text(
        json.dumps(
            {
                "manifest_sha256": hashlib.sha256(
                    (source / "manifest.json").read_bytes()
                ).hexdigest(),
                "new_environment_manifest": manifest["source_revision"],
                "baseline_files": len(baselines),
            },
            indent=2,
        )
        + "\n"
    )
    print(
        f"Revalidated both domains and {len(manifest['files'])} file hashes; packaged {output / 'frozen-evidence.zip'}"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("runs/deepseek-envs-20261113-1000"))
    parser.add_argument("--output", type=Path, default=Path("demos/hans-update/dist"))
    args = parser.parse_args()
    build(args.source.resolve(), args.output.resolve())
