# EnvironmentExpander

Expand an existing database while preserving original records, then run tools against the expanded state.
The repository contains a schema-driven SQLite generator, validated tau² retail/airline expansion, frozen tool environments, an algorithmic Python tool exporter, and a trainer-neutral rollout/reward interface.

The two main workflows are different:

| Your input | Workflow | Output |
| --- | --- | --- |
| Any supported SQLite database | Inspect its schema, configure a recipe, generate and validate rows | Expanded SQLite database, recipe, checks, diversity measurements, and artifact hashes |
| A supported tau² retail or airline database | Generate linked records, publish a frozen snapshot, export registered tools | Expanded benchmark database plus callable Python methods bound to the original implementations |

An arbitrary database does not contain enough information to invent its business tools.
For new domains, you must supply tool implementations and task-specific checks.
The tau² exporter works algorithmically because those tools already exist in Python.

Reviewed recipes can also gate a build on behavioral coverage, so seed behaviors such as alternate shipping addresses must survive expansion.
The full tau² telecom document has a lossless SQLite mapping, and its expansion runs on the pinned native tools.
See [the November 19 acceptance notes](docs/acceptance-2026-11-19.md) for the coverage, telecom and rule-discovery results.
Recipes can plant reviewed hidden rules, such as an unwritten upgrade practice, and the build proves each one is planted, discoverable from the data and absent from agent-facing text.
See [planted hidden rules](docs/recipes.md#planted-hidden-rules) and [the November 25 hotel demo](docs/hidden-rules-2026-11-25.md), which runs with `.venv/bin/python scripts/demo_hidden_rules.py`.

## Published datasets

The December 11 release is ten public datasets on Hugging Face, all under the MIT license.
Each one holds an expanded SQLite environment, agent tool schemas, a policy, a standard-library Python tool package, and the build receipts.
Every dataset with planted hidden rules keeps them in `ground_truth/`, which is for graders and must stay out of the agent's context.
The `-subtle` datasets plant the same rules at weaker rates, and the `-control` datasets use the same recipe with every planted case removed.

| Dataset | Seed | Tools | Hidden rules |
| --- | --- | --- | --- |
| [hotel-upgrades](https://huggingface.co/datasets/mokner99/environmentexpander-hotel-upgrades-20261211) | Hotel prototype | 8 | Couples are upgraded more often; signature hotels decline guests without a loyalty membership |
| [hotel-loyalty-city](https://huggingface.co/datasets/mokner99/environmentexpander-hotel-loyalty-city-20261211) | Hotel prototype | 8 | Gold members are upgraded at signature hotels; Miami hotels decline business guests |
| [hotel-subtle](https://huggingface.co/datasets/mokner99/environmentexpander-hotel-subtle-20261211) | Hotel prototype | 8 | The hotel-upgrades rules at weaker rates |
| [hotel-control](https://huggingface.co/datasets/mokner99/environmentexpander-hotel-control-20261211) | Hotel prototype | 8 | None |
| [chinook-store](https://huggingface.co/datasets/mokner99/environmentexpander-chinook-store-20261211) | [Chinook](https://github.com/lerocha/chinook-database) | 14 | New customers in Brazil and Germany go to fixed support agents 90 percent of the time |
| [chinook-subtle](https://huggingface.co/datasets/mokner99/environmentexpander-chinook-subtle-20261211) | Chinook | 14 | The same routing 60 percent of the time |
| [chinook-control](https://huggingface.co/datasets/mokner99/environmentexpander-chinook-control-20261211) | Chinook | 14 | None |
| [northwind-trading](https://huggingface.co/datasets/mokner99/environmentexpander-northwind-trading-20261211) | [Northwind SQLite](https://github.com/jpwhite3/northwind-SQLite3) | 11 | Order lines to Brazil get 10 percent off; Beverages lines get 5 percent off |
| [northwind-control](https://huggingface.co/datasets/mokner99/environmentexpander-northwind-control-20261211) | Northwind SQLite | 11 | None |
| [tau2-telecom](https://huggingface.co/datasets/mokner99/environmentexpander-tau2-telecom-20261211) | tau² telecom | 13 | None; 4 customers expanded to 254 in three builds that load into the pinned tau² tools |

`scripts/build_tool_datasets.py` builds and packages the nine tool datasets, and `scripts/package_telecom_release.py` packages the accepted telecom release.
`scripts/publish_datasets.py --check` checks every package, and `--token-file PATH --public` uploads each one, verifies a fresh download against its file hashes and only then makes it public.
The tau² retail expansion is not in this release, because its generated customers share ZIP codes more often than the seed's.

## Install

Python 3.11+ is supported for the application.
The pinned tau² tool runtime needs Python 3.12 or 3.13; the instructions use 3.13.
The worker uses POSIX process APIs, so use Linux or macOS rather than native Windows.
No GPU or local model is required.

These commands use `uv`:

```sh
git clone https://github.com/maokner/environmentexpander.git
cd environmentexpander
uv venv .venv --python 3.13
uv pip install --python .venv/bin/python -e '.[dev]'
```

Alternatively, create a Python virtual environment with `python3 -m venv .venv` and install with `.venv/bin/python -m pip install -e '.[dev]'`.
Run commands from the repository root.

## Try database expansion without an API key

```sh
.venv/bin/expander example warehouse runs/warehouse
.venv/bin/expander build runs/warehouse runs/warehouse/recipe.json \
  --output runs/builds --no-model
```

The seed has three warehouses and two shipments.
The recipe adds 30 shipments, allocates unique IDs and valid warehouse references, balances three priority classes, and calculates `total = quantity × unit_price`.
The original rows remain unchanged.
No model calls are made.

The command prints a build ID and report.
Look under `runs/builds/<build-id>/` for `clean.sqlite`, `recipe.json`, `report.json`, `manifest.json`, and `environment.zip`.
A `messy.sqlite` copy and a manifest of deliberately removed values are also included; with the default zero mess rate it matches the clean output.
Failed builds do not publish a completed package.

## Expand your own SQLite database

```sh
.venv/bin/expander import your.sqlite runs/source
```

This creates a seed snapshot and a starter `runs/source/recipe.json`.
The starter keeps existing table sizes, so edit each relevant entity's `target_count` before building.
A target count is the final table size, not the number of rows to add.
Keep every table in the recipe, including unchanged parent tables.

```sh
.venv/bin/expander build runs/source runs/source/recipe.json \
  --output runs/builds --no-model
```

Generators support sequences, references, source sampling, balanced or weighted choices, numeric/date values, text, joint model-generated fields, and derived arithmetic.
Sample related fields together to preserve known tuples; for example, keep city, state, and ZIP together.
Set explicit diversity targets for meaningful values, rather than counting new IDs as diversity.
SQLite constraints and configured hard rules are checked independently of the model.

See [recipe fields and rules](docs/recipes.md) and [generation behavior, diversity, and caching](docs/generation-pipeline.md).
For the local recipe editor, run `.venv/bin/expander serve` and open `http://127.0.0.1:8765`.

## Optional model-generated data

Copy `.env.example` to `.env` and set your own gateway key, HTTPS base URL, and model.
The repository-local `.env` loads automatically; explicit process environment settings take precedence.
The real `.env`, generated datasets, responses, and credentials are excluded from Git.
A gateway compatible with the configured structured Chat Completions interface is required.

```sh
.venv/bin/expander recommend runs/source runs/recommended.json \
  --backend gateway --add-rows 100 \
  --guidance 'Use coherent related fields, varied scenarios, and explicit diversity targets.'
# Inspect the proposed generators and rules before using this recipe.
.venv/bin/expander build runs/source runs/recommended.json \
  --output runs/builds --cache runs/model-cache
```

Recommendations can miss domain relationships.
Inspect the recipe and confirm only rules you accept; do not automatically trust a model proposal.
Use `--no-model` to prohibit generation calls, and omit `--cache` when response reuse is unwanted.
See [gateway configuration](docs/gateway.md).

## Expand tau2 retail and get executable Python tools

This is the complete no-model path from a fresh checkout.
First install the pinned upstream source and this project in a separate worker environment:

```sh
git clone https://github.com/sierra-research/tau2-bench.git runs/tau2-upstream
git -C runs/tau2-upstream checkout c06b07dd7c4d4ec61ba6ff9bcdf0b15dd7ef36d4
uv venv runs/tau2-venv --python 3.13
uv pip install --python runs/tau2-venv/bin/python \
  -e runs/tau2-upstream -e . audioop-lts
```

`audioop-lts` is needed by upstream imports on Python 3.13, including this text-only tool path.
Keep the checkout at this revision with no modified tracked files.
The virtual environment's Python path must be passed as written; do not resolve its symlink to a different interpreter.

Generate linked retail records and publish a frozen snapshot:

```sh
runs/tau2-venv/bin/python scripts/generate_retail_environment.py \
  --checkout runs/tau2-upstream --seed 42 --output runs/retail-expanded
```

This generator adds one seed-sized cohort: with the pinned source, 500 customers and 1,000 orders.
It preserves the original catalog and records, uses source vocabulary and geographic tuples, recombines available variants, and validates references, payment histories, and customer quality.
It makes no model calls, but it also does not invent new vocabulary or guarantee every possible domain invariant.
The full generated records are in `runs/retail-expanded/generated/`; executable frozen inputs are in `runs/retail-expanded/snapshot/`.

Export every registered retail tool:

```sh
.venv/bin/python -m expander.tool_adapter \
  --snapshot runs/retail-expanded/snapshot --checkout runs/tau2-upstream \
  --output runs/python-tools
```

This produces `runs/python-tools/retail_python/` and `runs/python-tools/retail_python.zip`.
The bundle contains the expanded database, all 16 registered tools as callable Python methods, schemas, policy, license, source hashes, and setup instructions.
The exporter reads the registered schemas and emits bindings to the original implementations.
No LLM chooses how each tool works.
These are JSON-compatible bindings with structured error observations, not dependency-free copies of upstream classes.

Call the functions from the repository root and look up a newly generated customer:

```python
import json
import sys
from pathlib import Path

sys.path.insert(0, "runs/python-tools")
from retail_python import ToolFunctions

additions = json.loads(Path("runs/retail-expanded/generated/additions.json").read_text())
customer_id = next(user_id for user_id, user in additions["users"].items() if user["orders"])

with ToolFunctions("runs/tau2-upstream", python="runs/tau2-venv/bin/python") as tools:
    print(tools.calculate(expression="2 + 3"))
    customer = tools.get_user_details(user_id=customer_id)
    print(customer["orders"])
```

Every instance and reset reconstructs private state.
Changes do not rewrite the frozen database.
Keep the project runtime, worker dependencies, and pinned checkout when using the exported bundle on another machine.
The raw functions do not enforce conversational confirmation by themselves; the task runner supplies that layer.

Validate every exported retail method against direct dispatch:

```sh
.venv/bin/python scripts/validate_python_adapter.py \
  --bundle runs/python-tools/retail_python --checkout runs/tau2-upstream \
  --python runs/tau2-venv/bin/python --output runs/adapter-validation.json
```

The check compares returned observations and complete resulting state for all registered methods, including native rejection paths, then verifies reset and snapshot preservation.
It is adapter validation, not a benchmark score for 16 successful business workflows.
See [Python tool export](docs/python-tool-adapter.md), [runtime isolation and limits](docs/environment-runtime.md), and [model-generated retail/airline records](docs/deepseek-environments.md).

## Rollouts, rewards, and training statistics

Prepare cancellation tasks from the retail snapshot above:

```sh
.venv/bin/python -m training prepare \
  --snapshots runs/retail-expanded/snapshot --checkout runs/tau2-upstream \
  --output runs/retail-tasks.jsonl --per-domain 2 --split dev
.venv/bin/python -m training run \
  --tasks runs/retail-tasks.jsonl --checkout runs/tau2-upstream \
  --python runs/tau2-venv/bin/python --output runs/retail-rollouts \
  --policy scripted --control reference --modes direct ptc
```

The scripted control checks the task machinery; it is not a model-performance result or learner training data.
Use `--policy gateway` for fresh teacher episodes, or connect an external learner through `PolicySample` and `collect_group`.
The current task profile evaluates cancellation/refund effects, ownership, confirmation, structured claims, and preservation of unrelated state.
It does not implement general conversational judging, all retail/airline workflows, or official tau² scoring.

Each run saves durable SQLite statistics and JSON exports, including turn kinds, tool calls, PTC source lines, actual reported token usage, latency, state hashes, policy errors, verification, and separate reward terms.
Python lexical-token counts are distinct from model tokens; missing model usage remains unknown.
Your trainer supplies the sampler, tokenizer, differentiable loss, model, and optimizer.
No optimizer or trained checkpoint is bundled here.
See [the trainer-neutral interface](training/README.md).

## Checks and repository layout

```sh
.venv/bin/python -m pytest -q
.venv/bin/ruff check .
.venv/bin/ruff format --check .
```

Browser tests require a Chromium installation: `.venv/bin/python -m playwright install chromium`.
Core tests use synthetic fixtures and make no model calls.
Tests requiring optional local benchmark artifacts skip when those artifacts are absent.

- `expander/`: generation, validation, snapshots, worker runtime, Python tool exporter, and local recipe editor.
- `expander/example_data/`: reproducible seeds and recipes.
- `scripts/`: retail, telecom and rule-discovery acceptance commands.
- `recipes/`: reviewed release recipes with behavioral coverage.
- `experiments/`: held-out experiment fixtures and keys.
- `training/`: task runner, evaluator, reward configuration, statistics store, and learner batch interfaces.
- `tests/`: automated checks.
- `docs/`: usage and implementation guides.

Generated runs, model logs, credentials, presentation sites, and tunnel configuration are kept outside the published source.
