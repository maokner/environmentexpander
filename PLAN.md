# EnvironmentExpander plan

## Status and next step

The SQLite generator expands reviewed recipes while preserving seed rows and checking constraints, domain rules, and diversity targets.
Recipes support coherent source tuples, jointly generated fields, derived values, and optional response caching.
See [the generation guide](docs/generation-pipeline.md).

The pinned tau2 runtime supports frozen retail and airline snapshots.
The no-model retail workflow expands the source by 500 customers and 1,000 orders and exports all 16 registered tools as callable Python methods.
See [the Python tool exporter](docs/python-tool-adapter.md) for the setup, execution, and parity checks.

The rollout harness supports cancellation and refund tasks with independent outcome checks and durable statistics for external trainers.
See [the training interface](training/README.md).

The next step is to use the expanded snapshots with the task-generation pipeline and measure task coverage and solvability.
Review domain constraints and keep training and evaluation cohorts separate before using generated trajectories for training.

## Remaining work

- Add task profiles beyond cancellation and refund.
- Extend recipe validation for temporal constraints and cyclic table dependencies.
- Add durable workbench jobs that can resume after a process restart.
