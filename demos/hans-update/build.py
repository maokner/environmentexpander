"""Build an offline evidence explorer from the actual frozen generation run."""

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
    for name, expected in manifest["files"].items():
        path = (source / name).resolve()
        if not path.is_relative_to(source.resolve()):
            raise ValueError("Manifest path escapes source")
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"Artifact changed: {name}")
    payload = {}
    for domain in ("retail", "airline"):
        root = source / domain

        def load(name, root=root):
            return json.loads((root / f"{name}.json").read_text())

        original, additions, expanded, report, tasks = map(
            load, ("original", "additions", "expanded", "report", "tasks")
        )
        assert merge(original, additions) == expanded
        validation = audit(original, additions, domain)
        assert validation["passed"], validation
        for name, value in (
            ("original", original),
            ("expanded", expanded),
            ("additions", additions),
        ):
            assert digest(value) == report[name + "_hash"]
        assert digest(tasks) == report["tasks_hash"]
        assert all(expanded[t][k] == row for t, rows in original.items() for k, row in rows.items())
        payload[domain] = {
            "additions": additions,
            "report": {k: v for k, v in report.items() if k != "source_checkout"},
            "tasks": tasks,
            "receipt": {
                "checks_rerun": "expander.tau_expansion.audit",
                "preserved_records": sum(map(len, original.values())),
                "merged_state_matches": True,
                "manifest_file_hashes_verified": True,
                "catalog": original.get("products", {}),
            },
        }
    output.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    template = (Path(__file__).parent / "src/index.html").read_text()
    (output / "index.html").write_text(template.replace("/*__EVIDENCE__*/{}", encoded))
    with ZipFile(output / "frozen-evidence.zip", "w", ZIP_DEFLATED) as archive:
        for name in sorted(manifest["files"]):
            archive.write(source / name, name)
        archive.write(source / "manifest.json", "manifest.json")
    print(
        f"Verified {len(manifest['files'])} file hashes; revalidated both expansions; built {output}"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("runs/deepseek-envs-20261113-001"))
    parser.add_argument("--output", type=Path, default=Path("demos/hans-update/dist"))
    args = parser.parse_args()
    build(args.source.resolve(), args.output.resolve())
