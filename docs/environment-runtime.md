# Frozen tau² tool environments

`Tau2Environment` runs pinned retail or airline tools against a frozen database in a separate process.
It supplies reset, step, state export, trace statistics, and cleanup.
The raw environment has no reward or conversational user simulator; `TrainingEpisode` adds the current cancellation task profile.

## Create a snapshot

Use [the README's pinned worker setup](../README.md#expand-tau2-retail-and-get-executable-python-tools).
For a no-model retail cohort:

```sh
runs/tau2-venv/bin/python scripts/generate_retail_environment.py \
  --checkout runs/tau2-upstream --seed 42 --output runs/retail-expanded
```

The script writes generated records and publishes `runs/retail-expanded/snapshot`.
To publish a separately generated full-schema retail or airline cohort:

```sh
runs/tau2-venv/bin/python -m expander.environment publish \
  runs/generated-domain runs/frozen-domain --checkout runs/tau2-upstream
```

The input must contain the complete artifacts produced by the full-schema generator, including its original state, additions, expanded state, schemas, source policy, license, and report.
An arbitrary SQLite build directory is not a compatible snapshot input.
The publisher independently validates the typed upstream model, source revision, additive preservation, references, financial checks, customer quality, tools, and policy.

Snapshots use `environmentexpander.snapshot/v1` and separate environment IDs for retail and airline.
A manifest pins file-byte hashes, source revision, raw JSON state, and normalized runtime-model state.
Raw and normalized hashes differ when typed model normalization adds defaults or changes numeric representations.
Snapshot publication validates executable inputs; it does not certify task solvability or training quality.

## Execute tools

```python
from expander.environment import Tau2Environment

with Tau2Environment(
    "runs/retail-expanded/snapshot",
    "runs/tau2-upstream",
    python="runs/tau2-venv/bin/python",
) as env:
    public = env.reset("Inspect the available tools.", seed=42)
    reply = env.step(
        {
            "kind": "tool",
            "tool": "calculate",
            "arguments": {"expression": "12 + 30"},
        }
    )
    env.step({"kind": "finish", "answer": "42"})
    diagnostics = env.result()
    final_state = env.export_state()
```

Reset exposes the public request, policy, registered tool schemas, interface, action schema, and limits.
Each instance and reset reconstructs fresh typed state.
Returned observations and exported state are serialized copies, not aliases to mutable worker objects.
Use one caller per instance and separate instances for concurrent episodes.
Keep the worker's virtual environment path intact rather than resolving its Python symlink.

Direct mode accepts a tool name and JSON arguments.
PTC mode accepts a bounded Python-subset program ending in a result dictionary and allows one tool call per turn, preserving source policy.
The interpreter rejects arbitrary imports and Python execution.
Program failures do not undo earlier tool mutations; the trace records what actually changed.
Tool argument types and undeclared fields are checked before invocation.
A finish action terminates execution and does not prove the task succeeded.
The raw result has no configured reward.

To use normal Python call syntax instead of action dictionaries, [export the Python adapter](python-tool-adapter.md).
State export and diagnostics are trusted host methods, not tools to expose wholesale to an agent.

## Limits and process boundary

Defaults are 64 action turns, 64 attempted tool calls, 16,000 action bytes, 32,000 observation bytes, and 256,000 transcript bytes.
Operation timeout is ten seconds, startup timeout thirty seconds, and wall budget five minutes.
Configure them with a `Limits` object or dictionary.
Truncation is explicit and counts encoded bytes.
Requests and responses have a 24 MB frame limit; the Linux worker has a 2 GiB address-space limit.

The parent bounds pipe writes and reads, including a worker that stops reading its input.
Timeout or protocol failure terminates the process group and marks final state unknown.
Reset can start a fresh worker after failure.
The worker receives a minimal environment without gateway keys, HOME, proxies, or inherited service credentials.
The source checkout must match the manifest revision and have no modified tracked files.
This is trusted-tool process isolation, not a complete filesystem or network sandbox for arbitrary Python.

The pinned airline tools allocate only three new reservation IDs and three certificates per episode and do not release seats on cancellation.
The adapter preserves that baseline behavior.
A differently versioned workload adaptation is needed before claiming large booking workloads or repaired seat accounting.
