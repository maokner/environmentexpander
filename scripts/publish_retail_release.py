"""Package the December 11 retail release for scripts/publish_datasets.py.

    .venv/bin/python scripts/publish_retail_release.py

The release (scripts/retail_seed_style_release.py) must have passed every gate, and its
Python tools must have been exported and validated against the pinned tau² tools.
"""

import hashlib
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / "runs/retail-r6-20261211"
OUT = RUN / "upload"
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
    review = acceptance["identity_review"]
    identities = acceptance["identities"]
    population = acceptance["population"]
    checks, scale = population["checks"], population["scale"]
    names = identities["checks"]["full_name_repeats"]
    units = identities["checks"]["second_address_line"]["observed"]
    exact = acceptance["exact_rules"]
    added = report["counts_added"]

    def percent(value):
        return f"{100 * value:.0f}%"

    return f"""---
license: mit
language:
- en
tags:
- synthetic
- sqlite
- tau2
- environment-generation
pretty_name: EnvironmentExpander tau² retail expansion
size_categories:
- 1K<n<10K
---
# EnvironmentExpander tau² retail expansion

This release expands the tau² retail environment by {added["users"]:,} customers and {added["orders"]:,} orders.
The 500 seed customers, 1,000 seed orders and 50-product catalog are unchanged.
Generation is code only and took {report["generation_seconds"]} seconds with no model calls.

## Files

- `retail/expanded.json` is the full tau² retail database, and `retail/additions.json` holds only the new records.
- `retail/snapshot/` loads directly into the pinned tau² retail tools.
- `retail/retail.sqlite` is a queryable projection; the `cohort` column marks seed and generated rows.
- `retail/python_tools/` runs the tau² retail tools on this data with no tau² install; see its README.
- `retail/tools.json`, `retail/policy.md` and `retail/source-license.txt` come from the pinned tau² source.
- `identity-vocabulary.json` and `geography-vocabulary.json` are the reviewed DeepSeek-drafted
  name, email, city, street and ZIP code lists used for new customers.
- `acceptance.json` and `gates.json` are the release receipts, and `adapter-validation.json` shows that the Python tools match direct calls to the pinned tau² tools.

## Customers

New customers have real-world identities instead of the seed's placeholders.
Every email and home address is unique, and none repeats a seed customer's.
First names and surnames are drawn together by heritage group and birth decade, so they go together as real names do, and an email's birth year fits the first name.
Full names repeat about as often as real ones do, never copy a seed customer's, and name plus ZIP code stays unique for the tau² lookup tool.
Emails use {identities["scale"]["email_providers"]} real providers in common formats, with regional internet providers only in the states they serve.
Addresses use residential ZIP codes weighted by residents in {scale["cities"]} cities of the seed's 13 states, and house numbers and the {percent(units)} of addresses with an apartment or unit line follow each city's density.
User IDs, order, payment and tracking IDs, payment methods and order histories follow the seed, so the tau² tools and policy work unchanged.
The 500 seed customers keep their `example.com` emails, because tau² tasks look customers up by them.

## Checks

| Check | Result |
| --- | --- |
| Customers sharing an email or home address | 0 |
| Pairs of customers sharing a full name | {names["pairs"]:,} (independent draws from the name vocabulary: {names["expected_pairs"]:,.0f}) |
| Record values the seed never has, outside declared departures | {sum(len(c.get("never_in_seed", {{}})) for c in exact["checks"].values())} |
| Generated customers a DeepSeek reviewer flagged as fake | {percent(review["this_release"]["generated_flag_rate"])} (placeholder controls: {percent(review["this_release"]["control_flag_rate"])}) |
| Blind DeepSeek judge on orders and payments | {percent(judge["this_release"]["mean_accuracy"])} correct; 50% is a coin flip |
| Classifier AUC on customers and orders, against the seed | {fidelity["users"]["auc"]} and {fidelity["orders"]["auc"]}; 0.5 means it cannot tell |
| Customers sharing a ZIP code within a seed-sized sample | {checks["zip_sharing"]["generated_subsample_mean"]} (seed {checks["zip_sharing"]["seed"]}) |

The classifier is a count-based naive Bayes over lexical features, scored on held-out records.
The judge and the classifier compare business records and system IDs with the seed, and leave out names, emails and street addresses, which replace the seed's placeholders on purpose.
All release gates passed: {", ".join(k for k, v in gates.items() if v)}.
The pinned tau² tools read every generated order and customer, and cancellation refunds and address changes were checked.

## Limits

The vocabularies are DeepSeek drafts that were reviewed but not checked against Census or USPS files.
Records keep the seed's business quirks, such as cancelled orders that keep a tracking number.
Two departures from the seed are declared: about 20% of processed or delivered orders with three or more items ship in two parts, and no generated basket lists an item twice, though 7 seed orders do.
Customers follow the seed's state mix, so the District of Columbia has more customers than its population alone would give it.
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
    shutil.copyfile(
        ROOT / "recipes/retail-identity-vocabulary.json", OUT / "identity-vocabulary.json"
    )
    shutil.copyfile(
        ROOT / "recipes/retail-geography-vocabulary.json", OUT / "geography-vocabulary.json"
    )
    validation = json.loads((RUN / "adapter-validation.json").read_text())
    assert validation["passed"], "The Python tools do not match the pinned tau² tools"
    shutil.copytree(
        RUN / "python-tools/retail_python",
        OUT / "retail/python_tools",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    for name in ("acceptance.json", "gates.json", "adapter-validation.json"):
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


def main():
    package()


if __name__ == "__main__":
    main()
