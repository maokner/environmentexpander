# Benchmark interface investigation

Research snapshot November 13, 2026.
Benchmark selection remains open.
This investigation did not install or execute AppWorld or tau2.
The separate dataset thread subsequently installed the maintained tau source at `c06b07dd7c4d4ec61ba6ff9bcdf0b15dd7ef36d4` and generated retail/airline expansions.
That generation pin differs from the release pin investigated below; neither is a working training adapter.
See [the generated environments](../deepseek-environments.md) for their actual runtime and provenance.

## AppWorld

Inspection pin: `StonyBrookNLP/appworld` commit `42b5bcf3cd334fee33f0c37c02070a9f5807add5`, resolved with `git ls-remote` during this investigation.
Before implementation, pin downloaded data and installed/unpacked app code as well as the repository commit.

The official interface opens `AppWorld(task_id=..., experiment_name=...)` as a context manager, obtains `world.task.instruction`, executes code through `world.execute(...)`, signals completion with the supervisor API, and evaluates with `world.evaluate()`.
The default execution is in the calling process and can preserve Python variables between actions.
Use the documented API/MCP tools for a direct-tool condition and code execution for a coding condition; the retail AST interpreter is not AppWorld's execution engine.
A restricted PTC subset would be a separate adaptation requiring coverage checks.
[Official README](https://github.com/StonyBrookNLP/appworld/blob/42b5bcf3cd334fee33f0c37c02070a9f5807add5/README.md).

The parallel-world guide requires unique experiment/task output identities and one live world per server process.
Unified mode therefore needs separate processes, not threads; decoupled mode needs separate servers.
Use a unique rollout suffix and fresh state per completion, even for repeated attempts on the same task.
The guide's released-solution verification is a replay compatibility test, not a fresh solver result.
[Official parallelization guide](https://github.com/StonyBrookNLP/appworld/blob/42b5bcf3cd334fee33f0c37c02070a9f5807add5/guides/parallelizing_worlds.md).

Proposed implementation: a per-rollout isolated worker owns the world and exposes initialize/execute/close over bounded JSON I/O.
Keep hidden evaluation and ground truth outside the model-code worker, checking whether upstream evaluation can operate on a saved final-state export without leaking tests.
That boundary, safe export, data license/access and tool-call accounting remain unverified.
Use official train/dev/test partitions plus lineage grouping for expansions; never load hidden solutions into the policy process.

## tau2 repository, release 2.0.0

Use `sierra-research/tau2-bench` tag `v2.0.0`, peeled commit `989d3285ae669e49503324bdb9981bf14fccedeb`.
The annotated tag object is `acd66c4d8681ce27ef0cbb4839d24f87218b9b9c`; the commit above is the source pin.
The repository has passed through tau3 branding to the October 2026 2.0 release.
The release warns that 2.0 scores are not comparable with 1.x.
[Official release](https://github.com/sierra-research/tau2-bench/releases/tag/v2.0.0).

This is distinct from the original `sierra-research/tau-bench` revision used by this repo's retail adapter.
Do not reuse task index 114, its policy, tool importer or reward semantics as though it were tau2-compatible.
The 2.0 package requires Python `>=3.12,<3.14`, while this workspace's Python is 3.14.4, so use a separate environment.
[Version-pinned package metadata](https://github.com/sierra-research/tau2-bench/blob/v2.0.0/pyproject.toml).

The pinned runner exports `build_environment`, `build_text_orchestrator`, `run_simulation`, and batch helpers.
Integrate at the low-level simulation/orchestrator or Gym boundary instead of using a batch CLI as a training step.
[Runner exports](https://github.com/sierra-research/tau2-bench/blob/v2.0.0/src/tau2/runner/__init__.py).
The environment exposes separate assistant and user tools, `make_tool_call(requestor=...)`, synchronization, initialization/state restoration and database hashes.
A reset must reconstruct both participants' state and initialization actions.
[Environment source](https://github.com/sierra-research/tau2-bench/blob/v2.0.0/src/tau2/environment/environment.py).
The pinned Gym adapter provides externally controlled assistant actions and a registered agent environment, with simulator/orchestrator synchronization.
Prototype this API with fake participants first; do not assume it is a plain synchronous tool loop.
[Gym source](https://github.com/sierra-research/tau2-bench/blob/v2.0.0/src/tau2/gym/gym_agent.py).

Freeze language pack, benchmark manifest, task definitions, simulator, judge versions and scoring settings.
The released text benchmark uses frozen subsets; default simulator and communication/NL judges can call remote models.
Custom expansions, deterministic user replacements, PTC policy changes or partial suites must be labeled as custom experiments.
Do not launch the default CLI expecting an offline run.
[Version-pinned run guide](https://github.com/sierra-research/tau2-bench/blob/v2.0.0/docs/running-the-benchmark.md).

Proposed implementation: make one isolated environment/orchestrator per rollout, bridge policy-generated assistant messages into Gym or a custom agent, route user actions separately, and score through the pinned evaluators in trusted processes.
Determine which reward components require remote judges and whether an offline training reward preserves the required policy checks before choosing RL tasks.
Replay gold actions and fresh solver attempts remain separate tests after Matt's environment review.
Neither benchmark has a runnable adapter in this scaffold; `RetailRollout` intentionally accepts only the existing original tau-bench derived scenario format.
