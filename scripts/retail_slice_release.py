"""Cut an agent-sized slice of the December 3 retail release and export its Python tools.

    runs/tau2-venv/bin/python scripts/retail_slice_release.py

The full release adds 20,000 customers, which makes a 79 MB state that is too large for the
tool worker's 24 MB frames and slow to hash on every call. The slice keeps 2,000 of the new
customers, chosen at random, with every order they placed, so no reference is cut. It is
then published and checked like a fresh cohort: the snapshot publisher re-runs the upstream
model, reference, financial and identity checks, the code-only realism checks run again on
the slice, and the exported Python tools must match direct calls to the pinned tau² tools.
The release's model-judge results are not rerun; the slice is a random subset of the
customers they judged.
"""

import json
import random
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from expander.fidelity import retail_fidelity, retail_identities, retail_population
from expander.snapshots import publish
from expander.tau_expansion import digest, merge, save

RELEASE = ROOT / "runs/retail-r5-20261203"
OUT = ROOT / "runs/retail-r5-slice-20261211"
CHECKOUT = ROOT / "runs/tau2-upstream"
WORKER = ROOT / "runs/tau2-venv/bin/python"
CUSTOMERS = 2000
SEED = 20261211


def main():
    if OUT.exists():
        raise SystemExit(f"{OUT} exists; remove it first")
    source = RELEASE / "retail"
    original = json.loads((source / "original.json").read_text())
    additions = json.loads((source / "additions.json").read_text())
    chosen = sorted(random.Random(SEED).sample(sorted(additions["users"]), CUSTOMERS))
    users = {key: additions["users"][key] for key in chosen}
    orders = {oid: additions["orders"][oid] for user in users.values() for oid in user["orders"]}
    if any(order["user_id"] not in users for order in orders.values()):
        raise SystemExit("An order of the slice belongs to a customer outside it")
    sliced = {"products": additions["products"], "users": users, "orders": orders}
    expanded = merge(original, sliced)

    generated = OUT / "generated"
    generated.mkdir(parents=True)
    for name in ("policy.md", "tools.json", "source-license.txt"):
        shutil.copyfile(source / name, generated / name)
    report = json.loads((source / "report.json").read_text())
    report |= {
        "release": "retail-r5-slice-20261211",
        "slice_of": "retail-r5-20261203",
        "slice": {"customers": CUSTOMERS, "seed": SEED, "orders": len(orders)},
        "additions_hash": digest(sliced),
        "expanded_hash": digest(expanded),
        "counts_added": {"users": len(users), "orders": len(orders), "products": 0},
    }
    save(generated / "original.json", original)
    save(generated / "additions.json", sliced)
    save(generated / "expanded.json", expanded)
    save(generated / "report.json", report)
    publish(generated, OUT / "snapshot", CHECKOUT)

    vocabulary = json.loads((ROOT / "recipes/retail-identity-vocabulary.json").read_text())
    geography = json.loads((ROOT / "recipes/retail-geography-vocabulary.json").read_text())
    checks = {
        "fidelity": retail_fidelity(original, sliced, personal=False),
        "population": retail_population(original, sliced),
        "identities": retail_identities(original, sliced, vocabulary, geography=geography),
    }
    subprocess.run(
        [
            sys.executable,
            "-m",
            "expander.tool_adapter",
            "--snapshot",
            str(OUT / "snapshot"),
            "--checkout",
            str(CHECKOUT),
            "--output",
            str(OUT / "python-tools"),
        ],
        check=True,
        cwd=ROOT,
    )
    subprocess.run(
        [
            sys.executable,
            "scripts/validate_python_adapter.py",
            "--bundle",
            str(OUT / "python-tools/retail_python"),
            "--checkout",
            str(CHECKOUT),
            "--python",
            str(WORKER),
            "--output",
            str(OUT / "adapter-validation.json"),
        ],
        check=True,
        cwd=ROOT,
    )
    summary = {
        "customers_added": len(users),
        "orders_added": len(orders),
        "passed": {
            "users_indistinguishable": checks["fidelity"]["users"]["passed"],
            "orders_indistinguishable": checks["fidelity"]["orders"]["passed"],
            "population_realistic": checks["population"]["passed"],
            "identities_unique_and_realistic": checks["identities"]["passed"],
        },
    }
    save(OUT / "checks.json", checks | {"summary": summary})
    print(json.dumps(summary, indent=1))
    if not all(summary["passed"].values()):
        raise SystemExit("The slice fails a realism check")


if __name__ == "__main__":
    main()
