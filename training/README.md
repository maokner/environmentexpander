# Optional training integration

This directory is separate from the application package and adds no trainer dependencies.
Start with [the decision](../docs/training/decision.md), [benchmark interfaces](../docs/training/benchmark-interfaces.md), and [episode contract](../docs/training/episode-contract-v1.md).

Run the CPU-only synthetic checks from the repository root:

```sh
CUDA_VISIBLE_DEVICES='' .venv/bin/python -m unittest discover -s training/tests -v
.venv/bin/ruff check training
.venv/bin/ruff format --check training
```

These commands import no ML runtime, download no model, call no gateway and provision no compute.
The tests patch original-tool loading with synthetic tools and temporary state; they exercise the existing retail Episode and interpreter.
They do not test original tau-bench tool semantics, AppWorld, tau2 2.0, chat templates, a real trainer or OS sandbox isolation.

`retail_adapter.py` wraps an existing prepared original tau-bench derived scenario without calling a model:

```python
from training.retail_adapter import RetailRollout

env = RetailRollout("path/to/approved/prepared/retail-scenario", "direct")
messages = env.messages()
observation = env.step({"kind": "finish", "order_ids": [], "refund_total": 0})
result = env.result()  # A fabricated completion should score zero.
```

This trusted local adapter is useful for protocol tests only; run production workers in an isolation boundary.
Validate manifests and review/solver evidence in a trusted publisher before admitting data to training.
`contract.py` checks minimum artifact integrity and split safety, with a separate training-evidence gate.
`sandbox.py` only builds an explicit restricted Docker argv and never runs it.
Its referenced `episode_worker` module does not exist yet; the container worker, parent I/O limits, timeout/cancellation cleanup and security tests are pending implementation.
`configs/pilot.json` is a proposal with launch disabled, not a runnable TRL configuration.

No optional trainer requirements file is supplied because the target GPU, checkpoint and lab stack are unconfirmed and the relevant trainer APIs are experimental.
Create a separate Python 3.12 or 3.13 environment and resolve a tested exact dependency lock after those decisions; do not alter this application's dependencies or install moving-main trainer builds into its environment.
Before enabling a training command, require immutable checkpoint/tokenizer/template revisions, explicit device selection, validated loss masks, a tested worker and approved data.
No local ML workload was run here.
