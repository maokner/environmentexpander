"""Publish the December 11 datasets to Hugging Face and verify them.

    .venv/bin/python scripts/publish_datasets.py --check
    .venv/bin/python scripts/publish_datasets.py --token-file PATH [--public] [--only NAME ...]

Every dataset is a folder that is already packaged: the tool datasets by
scripts/build_tool_datasets.py and telecom by scripts/package_telecom_release.py. Each
repository is created private. Without --public, an existing public one is refused; with it,
a repository is made public only after its upload passes verification. The token file is
read once and deleted. After each upload, a fresh download is checked against the folder's
file hashes, and every SQLite file must pass its integrity and foreign key checks.
Receipts are merged into runs/datasets-20261211/publication.json.
"""

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "runs"
OUT = RUNS / "datasets-20261211"
DATE = "20261211"
TOOL_DATASETS = [
    "hotel-upgrades",
    "hotel-loyalty-city",
    "hotel-subtle",
    "hotel-control",
    "chinook-store",
    "chinook-subtle",
    "chinook-control",
    "northwind-trading",
    "northwind-control",
]
FOLDERS = {name: OUT / name / "package" for name in TOOL_DATASETS} | {
    "tau2-telecom": RUNS / "telecom-native-20261211/upload",
}


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def hashes(folder):
    return {
        str(p.relative_to(folder)): sha256(p)
        for p in sorted(folder.rglob("*"))
        if p.is_file() and p.name != "manifest.json" and "__pycache__" not in p.parts
    }


def check_sqlite(path):
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise SystemExit(f"{path} fails its integrity check")
        if db.execute("PRAGMA foreign_key_check").fetchall():
            raise SystemExit(f"{path} has dangling foreign keys")


def check(name, folder):
    """Refuse a package that is incomplete or whose card breaks the writing rules."""
    if not folder.is_dir():
        raise SystemExit(f"{name}: {folder} is missing; package it first")
    card = (folder / "README.md").read_text()
    if not card.startswith("---\n") or "—" in card:
        raise SystemExit(f"{name}: README.md needs front matter and no em dash")
    if any(folder.rglob("__pycache__")):
        raise SystemExit(f"{name}: remove __pycache__ before publishing")
    for path in folder.rglob("*.sqlite"):
        check_sqlite(path)
    files = hashes(folder)
    (folder / "manifest.json").write_text(json.dumps({"files": files}, indent=2) + "\n")
    return files


def publish(api, token, name, folder, public):
    from huggingface_hub import snapshot_download

    repo = f"{api.whoami()['name']}/environmentexpander-{name}-{DATE}"
    api.create_repo(repo_id=repo, repo_type="dataset", private=True, exist_ok=True)
    if not public and not api.repo_info(repo, repo_type="dataset").private:
        raise SystemExit(f"{repo} exists and is public; refusing to upload")
    revision = api.upload_folder(
        repo_id=repo,
        repo_type="dataset",
        folder_path=folder,
        commit_message=f"Publish {name} environment dataset",
    ).oid
    downloaded = Path(
        snapshot_download(
            repo_id=repo,
            repo_type="dataset",
            revision=revision,
            token=token,
            local_dir=OUT / "downloaded" / name,
            force_download=True,
        )
    )
    manifest = json.loads((downloaded / "manifest.json").read_text())
    for path, expected in manifest["files"].items():
        if sha256(downloaded / path) != expected:
            raise SystemExit(f"{repo}: downloaded {path} differs from the package")
    for path in downloaded.rglob("*.sqlite"):
        check_sqlite(path)
    if public:
        api.update_repo_settings(repo_id=repo, repo_type="dataset", private=False)
    return {
        "repo_id": repo,
        "private": api.repo_info(repo, repo_type="dataset").private,
        "revision": revision,
        "url": f"https://huggingface.co/datasets/{repo}",
        "downloaded_files_verified": len(manifest["files"]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--token-file", type=Path)
    parser.add_argument("--check", action="store_true", help="Check packages and stop")
    parser.add_argument("--public", action="store_true", help="Make each verified repo public")
    parser.add_argument("--only", nargs="*", choices=sorted(FOLDERS))
    args = parser.parse_args()
    names = args.only or list(FOLDERS)
    for name in names:
        files = check(name, FOLDERS[name])
        print(f"{name}: {len(files)} files ready")
    if args.check:
        return
    if args.token_file is None:
        raise SystemExit("Pass --token-file to publish")
    from huggingface_hub import HfApi

    token = args.token_file.read_text().strip()
    args.token_file.unlink(missing_ok=True)
    api = HfApi(token=token)
    receipts_path = OUT / "publication.json"
    receipts = json.loads(receipts_path.read_text()) if receipts_path.exists() else {}
    for name in names:
        receipts[name] = publish(api, token, name, FOLDERS[name], args.public)
        receipts_path.write_text(json.dumps(receipts, indent=2) + "\n")
        print(name, receipts[name]["url"], receipts[name]["revision"])


if __name__ == "__main__":
    main()
