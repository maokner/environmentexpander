# Export an expanded tau² environment as Python tools

The exporter creates callable bindings for every tool registered by a supported frozen tau² snapshot.
It currently supports the retail and airline schema/runtime domains; the complete no-model retail workflow is exercised end to end.
An unrelated SQLite schema needs its own tools before it can be exported as an executable environment.

## Set up and expand retail

Follow [the README installation](../README.md#expand-tau2-retail-and-get-executable-python-tools) to install the pinned tau² checkout in `runs/tau2-upstream` and its Python 3.13 worker in `runs/tau2-venv`.
The application package must be installed in the worker as well as in the calling environment.

```sh
runs/tau2-venv/bin/python scripts/generate_retail_environment.py \
  --checkout runs/tau2-upstream --seed 42 --output runs/retail-expanded
.venv/bin/python -m expander.tool_adapter \
  --snapshot runs/retail-expanded/snapshot --checkout runs/tau2-upstream \
  --output runs/python-tools
```

Choose new output directories for new runs.
The specialized generator adds one seed-sized cohort with new identities, orders, histories, and catalog combinations.
It uses existing name vocabulary and geographic tuples, so a new seed is not proof of semantic novelty.
The publisher validates the typed upstream database, references, preservation, financial checks, customer quality, tools, and source policy before freezing executable inputs.

## What the exporter does

1. Validate snapshot hashes and require the clean pinned checkout.
2. Enumerate registered tool schemas, not guessed tool names.
3. Map supported JSON parameter shapes to typed Python keyword arguments, preserving optional argument omission.
4. Generate and parse a module containing one method per registered tool.
5. Bind each method to the original tool implementation through the isolated worker.
6. Package only allowlisted snapshot files, the module, original tool source for inspection, license, instructions, and hashes.

No LLM call is involved.
The original business logic already exists in tau² as Python.
The exporter preserves it rather than producing independent approximations.
Unsupported or conflicting Python identifiers are rejected rather than silently renamed.
Inputs are checked again by the upstream typed schema in the worker.

## Use the generated package

```python
import sys

sys.path.insert(0, "runs/python-tools")
from retail_python import ToolFunctions

with ToolFunctions("runs/tau2-upstream", python="runs/tau2-venv/bin/python") as tools:
    answer = tools.calculate(expression="2 + 3")
    product_types = tools.list_all_product_types()
    state = tools.state()
    statistics = tools.statistics()
```

`tools.py` contains explicit signatures for all 16 retail tools, including reads, cancellation, address/item/payment changes, returns, exchange, and transfer.
The methods return JSON-compatible observations with structured errors, rather than native upstream objects or exceptions.
Python itself rejects undeclared keyword arguments before dispatch; the worker checks values and tool semantics.

Each instance owns a fresh worker and database copy.
`reset(seed=...)` restores initial state, `state()` returns a serialized copy, and `close()` terminates the worker.
The context manager resets on entry and closes on exit.
Calls consume configured tool and turn budgets.
The expanded snapshot file stays unchanged.

The raw tool layer does not authenticate a conversation or obtain user confirmation for you.
Use `TrainingEpisode` for task/policy guards, a user-confirmation simulator, and independent rewards.
Never expose state export or arbitrary host-object methods as model tools.
The worker accepts registered JSON calls; it is not an arbitrary-code sandbox.

## Exported files and portability

The output contains a directory such as `retail_python/` and a matching ZIP.
The directory contains `tools.py`, `__init__.py`, `snapshot/`, `upstream_tools.py.txt`, `adapter-manifest.json`, and `README.md`.
The snapshot holds the complete expanded database, tool schemas, policy, report, original license, and a manifest.

The package requires EnvironmentExpander, the pinned tau² checkout, and a compatible worker interpreter with the upstream dependencies.
On another machine, install these dependencies, extract the package somewhere on `sys.path`, and supply that machine's checkout/interpreter paths.
No model credentials are needed to run the tools.

## Validate the bindings

```sh
.venv/bin/python scripts/validate_python_adapter.py \
  --bundle runs/python-tools/retail_python --checkout runs/tau2-upstream \
  --python runs/tau2-venv/bin/python --output runs/adapter-validation.json
```

The retail fixture discovers eligible generated users by comparing the expanded snapshot with the source database; it does not depend on a particular seed or customer prefix.
Every registered method is compared with direct pinned-tool dispatch on equal state.
Observations and complete resulting databases must match after every call.
The report separates successful calls from matching native rejection paths, then checks reset, unknown-argument rejection, and snapshot preservation.
This is adapter parity, not a claim that every business workflow is solvable or correctly rewarded.
