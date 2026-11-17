# Trainer-neutral rollouts, rewards, and statistics

This package runs tool-use episodes, independently checks outcomes, computes configurable rewards, and stores the evidence.
It does not choose a training library, load model weights, or run an optimizer.
The current task profile is cancellation/refund handling on frozen tau² retail or airline state.

## Prepare and run tasks

First create the snapshot using [the no-model retail workflow](../README.md#expand-tau2-retail-and-get-executable-python-tools).
A single published snapshot is enough:

```sh
.venv/bin/python -m training prepare \
  --snapshots runs/retail-expanded/snapshot --checkout runs/tau2-upstream \
  --output runs/retail-tasks.jsonl --per-domain 2 --split dev
.venv/bin/python -m training run \
  --tasks runs/retail-tasks.jsonl --checkout runs/tau2-upstream \
  --python runs/tau2-venv/bin/python --output runs/reference-rollouts \
  --policy scripted --control reference --modes direct ptc
```

Use new output directories for new runs.
You can also provide a snapshot parent containing `retail/` and `airline/` and select domains with `--domains retail airline`.
Task preparation selects generated customers, binds their task to immutable snapshot hashes, and does not read benchmark gold actions.
Retail tasks request every pending order for the customer; airline tasks select a reservation eligible under the narrower implemented cancellation profile.
The source-policy clock is May 15, 2024 at 15:00 EST.

`--control noop`, `fabricated`, and `no_confirmation` exercise failure paths.
`wrong_reason` is retail-only.
Scripts can read private task state to produce known controls; their traces are excluded from learner batches and SFT exports.
They test the machinery rather than model performance.

For fresh teacher episodes, configure [the gateway](../docs/gateway.md) and use `--policy gateway`.
`--members 4` collects four independent episodes per task and interface.
The gateway does not use the generation-response cache or claim a verified deterministic provider seed.
Teacher outputs are labelled `teacher_gateway` and have no invented token IDs or behavior log probabilities.

## Episode and evaluator behavior

`TrainingEpisode` provides `reset()`, `messages()`, `step(action)`, `result()`, and `close()`.
The sampler sees only public policy, tools, requests, actions, and observations.
Private verifier targets and expected results are not passed as model tools or messages.
Use a context/finally cleanup boundary around an episode.

The confirmation simulator checks structured record IDs, reason, and refund total against the inspected request and payment histories before replying yes.
It does not reveal a gold ID or refund amount after an incorrect guess.
Host guards run before mutations in both direct and PTC modes.
They enforce authentication where required, ownership, inspection, confirmation, cancellation scope, reasons, and duplicate cancellation checks for the supported profile.
This is not a full conversational policy judge.

The evaluator calculates expected effects without calling mutation tools.
Success requires the expected entire database, correct structured IDs and refund claims, a completed episode, and no policy violations.
That catches missing refunds, incorrect amounts, unrelated mutations, and fabricated completion claims.
The natural-language final answer is retained but not semantically graded.
Money comparisons use integer cents.

Default reward is one for verified success and zero for other evaluated outcomes.
The example [reward configuration](configs/rewards.json) adds configurable penalties for policy violations, tool errors, invalid actions, calls, and actual completion tokens.
Pass it with `--reward-config training/configs/rewards.json`.
Scalar reward, terms, configuration, raw counters, and verification components are stored separately for later recomputation.
Token penalties require actual usage; missing usage remains unknown.
Infrastructure and backend failures have `reward=null` and are excluded from learner batches.

These are custom task rewards, not official tau² scores.
Booking, exchanges, broad user simulation, seat-capacity repair, and natural-language judging require separate profiles and checks.
The source airline cancellation implementation does not release seats; this adapter preserves that behavior.

## Connect your trainer

Implement a sampler with `policy_id`, `source="learner"`, and `sample(messages, *, seed)` returning `PolicySample` from `training.policies`.
Each sample contains:

| Field | Meaning |
| --- | --- |
| `action` | Parsed JSON action, or `None` if the learner emitted unparsable text |
| `text` | Actual sampled JSON text, matching the action when parsed |
| `usage` | Actual prompt/completion counts and optional total usage |
| `model_id`, `generation_settings`, `latency_seconds` | Sampler identity and diagnostics |
| `token_data` | Actual prompt/response token IDs, response mask, behavior log probabilities, checkpoint revision, and tokenizer hash |

A malformed action produces bounded feedback and consumes a turn.
A sampler/protocol failure is retained as a failure record without a training reward.
Your sampler owns inference timeout and validates its IDs/masks against its tokenizer and chat template.
The harness checks alignment and finite values; it cannot establish an externally claimed tokenizer identity by itself.

```python
from training.runner import collect_group
from training.store import RolloutStore
from training.tasks import load_tasks

# learner implements the sampler contract above.
# Use a training manifest backed by snapshots reserved for training.
task = load_tasks("runs/train-tasks.jsonl")[0]
with RolloutStore("runs/learner-group") as store:
    store.start_run("iteration-1", {"checkpoint": "immutable-checkpoint-hash"})
    collected = collect_group(
        task,
        "runs/tau2-upstream",
        policy=learner,
        python="runs/tau2-venv/bin/python",
        mode="direct",
        store=store,
        run_id="iteration-1",
        members=4,
    )
    store.summary()
    groups = collected["groups"]
```

`grpo_groups` requires actual eligible learner samples from a training split, with matching task, initial state, interface, reward definition, behavior checkpoint, and tokenizer.
It standardizes group rewards using population standard deviation.
A constant-reward group has zero advantages and `learning_signal=false`.
Prompt and environment tokens receive zero policy-loss masks.
Your trainer computes the differentiable loss and any reference-model regularization, then updates checkpoints between groups.
`clipped_objective_statistics` is a CPU numerical reference, not an optimizer.

The task loader rejects repeated IDs and cross-split snapshot/lineage leakage within a manifest.
Use independent train/dev/test snapshots and audit disjointness across manifests before combining datasets.
A development manifest cannot enter the default learner batch path.

Successful, error-free training-split teacher or learner runs can be exported as supervised candidates:

```sh
.venv/bin/python -m training export-sft runs/training-teacher runs/sft-candidates.jsonl
```

The export excludes scripts, dev/test data, system/user/tool/simulator loss targets, and invalid or failed episodes.
Gateway actions use canonical JSON rather than the provider's raw token sequence.
Tokenize with your actual chat template and verify token-level assistant masks before training.

## Stored files and counters

Each run contains `statistics.sqlite`, incremental `steps.jsonl`, completed `rollouts.jsonl`, episode JSON files, and `summary.json`.
SQLite uses full synchronous transactions and is authoritative if an export is interrupted.
Each completed step commits separately; an interrupted episode retains its steps with status `running`.
There is no automatic conversation resume.
Use one collector/writer per store.

Records include task/snapshot/source hashes, seeds, policy/checkpoint provenance, actions and observations, errors and policy blocks, state hashes, timing, actual token usage, verification, reward terms, and learner token metadata when available.
Turn counts separate direct calls, PTC programs, messages, finish, and total policy actions.
PTC source counters record physical and nonblank/noncomment lines, UTF-8 bytes, and Python lexical tokens.
Docstrings count as source lines; Python lexical tokens are distinct from model tokens.
Code-only model tokens stay unknown when the provider reports only whole-response usage.

The `episode_statistics` SQL view exposes common scalar metrics:

```sql
SELECT domain, mode, policy_source, count(*) AS episodes,
       avg(success) AS success_rate, avg(reward) AS mean_reward,
       avg(tool_attempts) AS mean_calls, sum(completion_tokens) AS tokens
FROM episode_statistics
WHERE reward IS NOT NULL
GROUP BY domain, mode, policy_source;
```

Summary output distinguishes completed from evaluated episodes, backend failures, missing usage, and reward dispersion.
No statistics imply that a model has been trained or improved.
