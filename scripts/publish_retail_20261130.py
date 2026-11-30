"""Package the November 30 retail release, publish it, then download and verify it.

    .venv/bin/python scripts/publish_retail_20261130.py --package-only
    .venv/bin/python scripts/publish_retail_20261130.py --token-file PATH

The token file is read once and deleted. The receipt records the pinned revision and the
hash and SQLite checks run on the downloaded copy.
"""

import argparse
import hashlib
import json
import shutil
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / "runs/retail-r3-20261130"
OUT = RUN / "upload"
REPO_NAME = "environmentexpander-retail-20261130"
PREVIOUS = "environmentexpander-20261118"
FILES = [
    "original.json",
    "additions.json",
    "expanded.json",
    "report.json",
    "tools.json",
    "policy.md",
    "source-license.txt",
    "retail.sqlite",
]


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def readme(acceptance, gates, report):
    fidelity, judge = acceptance["fidelity"], acceptance["blind_judge"]
    earlier = acceptance["fidelity_comparisons"].get("november_19", {})
    added = report["counts_added"]
    return f"""---
license: mit
language:
- en
tags:
- synthetic
- sqlite
- tau2
- environment-generation
pretty_name: EnvironmentExpander tau2 retail release 2026-11-30
size_categories:
- 10K<n<100K
---
# EnvironmentExpander tau² retail release, November 30, 2026

This release expands the tau² retail environment by {added["users"]:,} customers and {added["orders"]:,} orders.
The 500 seed customers, 1,000 seed orders and 50-product catalog are unchanged.
Generation is code only and took {report["generation_seconds"]} seconds with no model calls.
It replaces the retail data in [{PREVIOUS}](https://huggingface.co/datasets/mokner99/{PREVIOUS}), whose generated customers were easy to tell from real ones.

## Files

- `retail/expanded.json` is the full tau² retail database, and `retail/additions.json` holds only the new records.
- `retail/snapshot/` loads directly into the pinned tau² retail tools.
- `retail/retail.sqlite` is a queryable projection; the `cohort` column marks seed and generated rows.
- `retail/tools.json`, `retail/policy.md` and `retail/source-license.txt` come from the pinned tau² source.
- `name-vocabulary.json` is the reviewed DeepSeek-drafted name list used for new customers.
- `acceptance.json` and `gates.json` are the release receipts.

## What changed from November 18

New records copy the seed's own formats for user IDs, emails, street and suite numbers, and order, payment and tracking IDs.
Names come from a reviewed list and follow the seed's name lengths.
Baskets draw from the whole catalog, including variants the catalog now marks unavailable, as about a third of seed order items are.

## Checks

| Check | November 19 | This release |
| --- | --- | --- |
| Classifier AUC, users | {earlier.get("users", {}).get("auc", "")} | {fidelity["users"]["auc"]} |
| Classifier AUC, orders | {earlier.get("orders", {}).get("auc", "")} | {fidelity["orders"]["auc"]} |
| Blind DeepSeek judge accuracy | {judge.get("november_19", {}).get("mean_accuracy", "")} | {judge["this_release"]["mean_accuracy"]} |

The classifier is a count-based naive Bayes over lexical features, scored on held-out records; 0.5 means it cannot tell generated from real records.
The judge sees eight real and eight generated customers per round and must name half; 0.5 is a coin flip.
All release gates passed: {", ".join(k for k, v in gates.items() if v)}.
The pinned tau² tools read every generated order and customer, and cancellation refunds and address changes were checked.

## Limits

The checks compare single records with the seed, which is itself synthetic.
Geography comes from the seed's 20 cities and 20 street names, so customers are far denser per zip code than in the seed.
Exact repeated baskets are more common than in the seed because the catalog is unchanged.
No hidden rules are planted in this release.
Solver difficulty and training quality have not been evaluated.
"""


def package():
    if OUT.exists():
        shutil.rmtree(OUT)
    (OUT / "retail").mkdir(parents=True)
    target = RUN / "retail"
    for name in FILES:
        shutil.copyfile(target / name, OUT / "retail" / name)
    shutil.copytree(target / "snapshot", OUT / "retail/snapshot")
    shutil.copyfile(ROOT / "recipes/retail-name-vocabulary.json", OUT / "name-vocabulary.json")
    for name in ("acceptance.json", "gates.json"):
        shutil.copyfile(RUN / name, OUT / name)
    acceptance = json.loads((RUN / "acceptance.json").read_text())
    gates = json.loads((RUN / "gates.json").read_text())
    report = json.loads((target / "report.json").read_text())
    assert all(gates.values()), gates
    (OUT / "README.md").write_text(readme(acceptance, gates, report))
    files = {
        str(p.relative_to(OUT)): sha256(p)
        for p in sorted(OUT.rglob("*"))
        if p.is_file() and p.name != "manifest.json"
    }
    (OUT / "manifest.json").write_text(json.dumps({"files": files}, indent=2) + "\n")
    print("packaged", len(files), "files")


def publish(token_file):
    from huggingface_hub import HfApi, snapshot_download

    token = token_file.read_text().strip()
    token_file.unlink(missing_ok=True)
    api = HfApi(token=token)
    repo = f"{api.whoami()['name']}/{REPO_NAME}"
    api.create_repo(repo_id=repo, repo_type="dataset", private=False, exist_ok=True)
    revision = api.upload_folder(
        repo_id=repo,
        repo_type="dataset",
        folder_path=OUT,
        commit_message="Release November 30 tau2 retail expansion with realism receipts",
    ).oid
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
    for name, expected in manifest["files"].items():
        assert sha256(downloaded / name) == expected, name
    with sqlite3.connect(downloaded / "retail/retail.sqlite") as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        counts = {
            table: db.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
            for (table,) in db.execute(
                "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
    receipt = {
        "repo_id": repo,
        "revision": revision,
        "url": f"https://huggingface.co/datasets/{repo}/tree/{revision}",
        "dataset_url": f"https://huggingface.co/datasets/{repo}",
        "downloaded_hashes_verified": len(manifest["files"]),
        "downloaded_sqlite_integrity": "ok",
        "downloaded_query_counts": counts,
    }
    (RUN / "publication.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt, indent=2))
    return api, repo


def point_previous_release(api, repo):
    """Add a notice to the earlier release's card; its pinned revisions stay unchanged."""
    previous = f"{repo.split('/')[0]}/{PREVIOUS}"
    path = api.hf_hub_download(previous, "README.md", repo_type="dataset")
    text = Path(path).read_text()
    marker = "<!-- superseded-retail -->"
    if marker in text:
        return
    notice = (
        f"{marker}\n> The retail data in this release is superseded by "
        f"[{REPO_NAME}](https://huggingface.co/datasets/{repo}), whose generated customers "
        "cannot be told apart from the tau² seed by the release's classifier and blind judge.\n"
        "> The files below are unchanged.\n\n"
    )
    head, sep, body = text.partition("\n---\n")
    updated = head + sep + notice + body if sep else notice + text
    api.upload_file(
        path_or_fileobj=updated.encode(),
        path_in_repo="README.md",
        repo_id=previous,
        repo_type="dataset",
        commit_message="Point retail users to the November 30 release",
    )
    print("updated", previous, "card")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--token-file", type=Path)
    parser.add_argument("--package-only", action="store_true")
    args = parser.parse_args()
    package()
    if args.package_only:
        return
    api, repo = publish(args.token_file)
    point_previous_release(api, repo)


if __name__ == "__main__":
    main()
