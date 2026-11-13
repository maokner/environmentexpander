# Validation receipt

Executed November 13, 2026 in `/home/matt/environmentexpander` with Python 3.14.4.
Application base commit was `e810b78b72e2a14e5bf2f432f4d6efd257fe3bb4`; existing application changes were uncommitted and preserved.
This thread added files only under `training/` and `docs/training/`.

Passed:

```text
CUDA_VISIBLE_DEVICES='' .venv/bin/python -m unittest discover -s training/tests -v
Ran 18 tests. OK.

.venv/bin/ruff check training
All checks passed!

.venv/bin/ruff format --check training
6 files already formatted.

.venv/bin/python -m json.tool training/configs/pilot.json
Valid JSON.
```

The fake-tool tests exercise the existing retail Episode, bounded interpreter and exact-state checker through direct and PTC action interfaces.
They check equivalent final outcomes, fresh reset, separate instance state, immutable input files, checker non-mutation, terminal-only reward, forged completion rejection, authentication enforcement, malformed action exhaustion, unsupported imports, wrong action modes, observation copying, artifact tampering, path traversal, version rejection, lineage/state leakage, paired modes, review evidence, and restricted container argv.
The isolation test uses two in-memory instances; no concurrent process isolation was tested.
The tool objects are synthetic and the environment is a one-order fixture.
These checks do not validate the upstream benchmark's real tools or the full reward threat model.

Research used current official framework documentation and version-pinned upstream sources.
`git ls-remote` resolved tau2 `v2.0.0` to commit `989d3285ae669e49503324bdb9981bf14fccedeb`, and AppWorld HEAD to inspection commit `42b5bcf3cd334fee33f0c37c02070a9f5807add5`.
The relevant November 11 transcript passage was read through connected Granola tools.
No gateway, reference solver, local ML runtime, model download, trainer, container launch, GPU workload or compute provisioning ran.
The existing six-task pilot results are prior evidence, not rerun evidence from this thread.

Outstanding acceptance work:

- Matt's environment review, final benchmark selection, lab trainer ownership, checkpoint and existing GPU allocation.
- Complete publisher schema and authenticated approval evidence tied to the full bundle, including policy and verifier changes.
- Actual AppWorld or tau2 adapter installation and fake-participant lifecycle tests in a compatible separate Python environment.
- Container worker, verifier separation, bounded parent I/O, deadline enforcement, cancellation cleanup and network/filesystem/resource-limit tests.
- Exact dependency lock and real tokenizer/template mask tests.
- Separately approved post-review reference replay and fresh solver attempts.
- Optimizer update, checkpoint reload and held-out evaluation on approved training compute.

The application plan and existing test files were left to the concurrent original thread.
The current next steps and precise later application patch proposal are in [the decision](decision.md).

## Combined review follow-up, November 13

The shared public prompt now drives both the recorded retail runner and optional adapter.
Approval and fresh-solver evidence bind all five artifacts and declared revisions through `bundle_sha256`, so policy changes also invalidate evidence.
The expanded synthetic suite passes 20 tests, including prompt equivalence and rejection of stale review and solver evidence after a policy change.
Reviewer authentication, chronology, worker isolation and real trainer execution remain outstanding.
Upstream schema and frozen snapshot/task equality for the separate retail/airline generation run were independently rechecked in its Python 3.13 environment without any solver or model call.
