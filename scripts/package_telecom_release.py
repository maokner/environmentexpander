"""Package an accepted telecom native release for Hugging Face.

    TELECOM_RELEASE=telecom-native-20261211 .venv/bin/python scripts/package_telecom_release.py

The release must already exist under runs/$TELECOM_RELEASE with a passing acceptance.json
(scripts/telecom_native_release.py). The package holds, for every accepted seed, the
expanded native tau² state, which ``TelecomDB.load`` reads directly, and its SQLite form.
Tool schemas are read from the pinned tau² tools with the worker interpreter, so they
match the code that runs against the data.
"""

import hashlib
import json
import os
import shutil
import subprocess
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RELEASE = os.environ.get("TELECOM_RELEASE", "telecom-native-20261211")
RUN = ROOT / "runs" / RELEASE
OUT = RUN / "upload"
CHECKOUT = ROOT / "runs/tau2-upstream"
WORKER = ROOT / "runs/tau2-venv/bin/python"
SEED = CHECKOUT / "data/tau2/domains/telecom/db.toml"

SCHEMAS = """
import json, sys
from tau2.domains.telecom.data_model import TelecomDB
from tau2.domains.telecom.tools import TelecomTools
db = TelecomDB.load(sys.argv[1])
tools = TelecomTools(db).get_tools()
print(json.dumps([tools[name].openai_schema for name in sorted(tools)]))
"""


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def readme(acceptance, builds, tool_names, revision, example):
    first = builds[0]
    counts = first["resolved_target_counts"]
    seed_counts = acceptance["seed_round_trip"]["row_counts"]
    rows = "\n".join(
        f"| `builds/seed-{b['seed']}` | {b['resolved_target_counts']['customer']} | "
        f"{b['resolved_target_counts']['line']} | {b['resolved_target_counts']['bill']} |"
        for b in builds
    )
    return f"""---
license: mit
language:
- en
tags:
- synthetic
- tau2
- agents
- tool-use
- environment-generation
pretty_name: EnvironmentExpander tau² telecom expansion
size_categories:
- 1K<n<10K
---
# EnvironmentExpander tau² telecom expansion

This dataset expands the tau² telecom environment from {seed_counts["customer"]} customers and {seed_counts["line"]} lines to about {counts["customer"]} customers and {counts["line"]} lines.
The seed records, plans and native identifiers are unchanged, and new identifiers continue the seed's numbering.
It loads directly into the pinned tau² telecom tools, so the upstream tasks, policy and user simulator keep working.

## Contents

| Path | What it is |
| --- | --- |
| `builds/seed-*/db.json` | Expanded native tau² telecom state, one per generation seed |
| `builds/seed-*/telecom.sqlite` | The same state as SQLite, for queries |
| `builds/seed-*/native-receipt.json` | Native tool checks run on that state |
| `tools.json` | OpenAI-style schemas of the {len(tool_names)} agent tools, read from the pinned tau² code |
| `policy/` | The upstream agent policy and tech support manual |
| `recipe.json` | The reviewed generation recipe |
| `acceptance.json` | Acceptance receipt for every build |
| `LICENSE-tau2` | License of the upstream policy and tool code |

| Build | Customers | Lines | Bills |
| --- | --- | --- | --- |
{rows}

## Running it

Install tau² at revision `{revision}`, then load a build in place of the upstream database:

```python
from tau2.domains.telecom.data_model import TelecomDB
from tau2.domains.telecom.environment import get_environment

env = get_environment(db=TelecomDB.load("builds/seed-{first["seed"]}/db.json"))
print(env.tools.get_customer_by_phone(phone_number="{example["phone_number"]}"))
```

That finds {example["full_name"]}, customer `{example["customer_id"]}`, one of the generated customers.
Each `get_environment` call copies the database, so every episode starts from the published state.
The user side, including device state, still comes from the upstream `user_db.toml`.

## Checks

Every build passed these checks before release:

- The native seed converts to SQLite and back with no change.
- Each expanded state converts to SQLite and back with no change.
- Generated rows pass the realism audit and the coverage checks against the seed's category mix.
- Independent SQL checks written from the native tool semantics found no violations.
- The pinned tau² tools read every generated record, and suspend, resume, roaming, data refuel and payment request change only the records they should.
- Planted corruptions are caught by those checks, which shows that the checks can fail.

## Limits

No hidden rules are planted in this dataset.
The upstream tasks refer to seed customers only, so the generated customers have no tasks yet.
Generated customers use real-world style names and addresses, while seed customers keep theirs.
The tau² simulated "now" is 2025-02-25, and generated dates stay before it.
"""


def main():
    acceptance = json.loads((RUN / "acceptance.json").read_text())
    if not acceptance["passed"]:
        raise SystemExit("The release did not pass acceptance")
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    builds = acceptance["builds"]
    for build in builds:
        folder = RUN / "builds" / f"seed-{build['seed']}" / build["build_id"]
        target = OUT / "builds" / f"seed-{build['seed']}"
        target.mkdir(parents=True)
        shutil.copyfile(folder / "expanded-native.json", target / "db.json")
        shutil.copyfile(folder / "clean.sqlite", target / "telecom.sqlite")
        shutil.copyfile(folder / "native-receipt.json", target / "native-receipt.json")
    first = OUT / "builds" / f"seed-{builds[0]['seed']}" / "db.json"
    schemas = subprocess.run(
        [str(WORKER), "-c", SCHEMAS, str(first)],
        check=True,
        capture_output=True,
        text=True,
        cwd=ROOT,
    ).stdout
    tools = json.loads(schemas)
    (OUT / "tools.json").write_text(json.dumps(tools, indent=2) + "\n")
    data = CHECKOUT / "data/tau2/domains/telecom"
    (OUT / "policy").mkdir()
    for name in ("main_policy.md", "tech_support_manual.md"):
        shutil.copyfile(data / name, OUT / "policy" / name)
    shutil.copyfile(CHECKOUT / "LICENSE", OUT / "LICENSE-tau2")
    shutil.copyfile(ROOT / "recipes/telecom-native.json", OUT / "recipe.json")
    shutil.copyfile(RUN / "acceptance.json", OUT / "acceptance.json")
    revision = subprocess.run(
        ["git", "-C", str(CHECKOUT), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    names = [t["function"]["name"] for t in tools]
    seed_ids = {c["customer_id"] for c in tomllib.loads(SEED.read_text())["customers"]}
    state = json.loads(first.read_text())
    example = next(c for c in state["customers"] if c["customer_id"] not in seed_ids)
    (OUT / "README.md").write_text(readme(acceptance, builds, names, revision, example))
    files = {
        str(p.relative_to(OUT)): sha256(p)
        for p in sorted(OUT.rglob("*"))
        if p.is_file() and p.name != "manifest.json"
    }
    (OUT / "manifest.json").write_text(json.dumps({"files": files}, indent=2) + "\n")
    print("packaged", len(files), "files with", len(names), "tools")


if __name__ == "__main__":
    main()
