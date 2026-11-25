"""Publish curated artifacts with a one-use token, then download and verify pinned files."""

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path

from huggingface_hub import HfApi, snapshot_download

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / "runs/release-20261118"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--token-file", type=Path, required=True)
    args = parser.parse_args()
    token = args.token_file.read_text().strip()
    api = HfApi(token=token)
    account = api.whoami()["name"]
    repo = f"{account}/environmentexpander-20261118"
    api.create_repo(repo_id=repo, repo_type="dataset", private=False, exist_ok=True)
    result = api.upload_folder(
        repo_id=repo,
        repo_type="dataset",
        folder_path=RUN / "upload",
        commit_message="Release validated November 18 expansion and measured usage receipts",
    )
    revision = result.oid
    info = api.repo_info(repo_id=repo, repo_type="dataset", revision=revision)
    assert info.sha == revision
    downloaded = Path(
        snapshot_download(
            repo_id=repo,
            repo_type="dataset",
            revision=revision,
            token=token,
            local_dir=RUN / "downloaded-huggingface",
            force_download=True,
        )
    )
    manifest = json.loads((downloaded / "manifest.json").read_text())
    checked = {}
    for name, expected in manifest["files"].items():
        actual = hashlib.sha256((downloaded / name).read_bytes()).hexdigest()
        assert actual == expected, name
        checked[name] = actual
    queries = {}
    for name in [
        "retail/retail.sqlite",
        "chinook/dataset.sqlite",
        "telecom/dataset.sqlite",
        "banking/dataset.sqlite",
    ]:
        with sqlite3.connect(downloaded / name) as db:
            assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
            queries[name] = {
                t: db.execute('SELECT count(*) FROM "' + t.replace('"', '""') + '"').fetchone()[0]
                for (t,) in db.execute(
                    "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                )
            }
    receipt = {
        "repo_id": repo,
        "revision": revision,
        "url": f"https://huggingface.co/datasets/{repo}/tree/{revision}",
        "dataset_url": f"https://huggingface.co/datasets/{repo}",
        "manifest_sha256": hashlib.sha256((downloaded / "manifest.json").read_bytes()).hexdigest(),
        "downloaded_hashes_verified": len(checked),
        "downloaded_sqlite_integrity": "ok",
        "downloaded_query_counts": queries,
    }
    (RUN / "publication.json").write_text(json.dumps(receipt, indent=2) + "\n")
    args.token_file.unlink(missing_ok=True)
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
