# Wednesday implementation plan

Deferred following Matt's November 11 scope correction.
The current deliverable is the expanded real tau-bench environment with demonstrable diversity; new reward functions, a rental training runner, and trainer integration are out of scope.
See [the benchmark case report](benchmark-case.md) for the active work.

Prepared November 10 for the November 11, 2026 meeting with Hans.
This plan uses the November 9 meeting and the current repository; paper reading and comparison belong in the separate research chat.

The next milestone should be one reproducible RL experiment on a verified tool environment.
Keep the expander as infrastructure and prioritize the environment, task distribution, reward, and training connection.
The Wednesday deliverable should demonstrate that connection, with an actual optimizer update if approved compute is already available.
A replay or teacher-generated trajectory is not an RL training result.

## What can be reused

- `expander/ptc/tools.py` provides real search, quote, and atomic booking tools.
- `expander/ptc/program.py` provides a bounded AST interpreter with program and tool-call limits.
- `expander/ptc/demo.py` provides isolated task databases, independent outcome checks, negative controls, and trajectory provenance.
- `expander/benchmark.py` runs official tau-bench retail tools and scoring while protecting rollout state from the checker's gold-action replay.
- `expander/retail_generation.py` already generates coherent baskets, payments, refunds, and shipments.

The implemented retail pilot is tau-bench, not tau2-bench.
It covers one task, index 114; the six rental tasks are a separate fixed demonstration.
The pilot and demonstrations are development evidence, not held-out evaluation.

## Implement in this order

### 1. Extract a reusable rental episode

Proposed home: `expander/rl/rental_env.py`.
Separate episode execution from the demo command and the model CLI.

- `reset(task_id, seed)` creates a fresh private database and returns the user request and permitted tool schemas.
- `step(action)` accepts either a direct tool call or an `execute_program` call and returns observation, termination, and execution metrics.
- Finalization computes reward from the initial database, final database, request, and actual execution trace.
- Each episode has explicit program-size, tool-call, turn, output-size, and wall-time limits, plus reliable cleanup.
- Parse failures and invalid actions produce bounded feedback so the policy can recover; exhaustion ends the episode as failure.
- Gold answers, hidden constraints, database paths, and verifier internals never enter the policy's observation.

Keep direct tool calling and PTC as two action interfaces over the same state, tools, task, and outcome checker.
Represent an entire program as one policy action while recording every underlying tool call.
Retain the bounded interpreter; arbitrary Python execution is unnecessary for the first experiment.

Acceptance: resetting the same task and seed restores identical initial state, concurrent episodes cannot affect each other, and verification cannot mutate the episode it scores.

### 2. Make the reward suitable for learning

Proposed home: `expander/rl/rewards.py`.
Reuse the current SQL-based eligibility, booking, price, and original-record checks.
Create a separate training verifier rather than weakening the frozen demo's checks.

Start with terminal reward 1 for the correct outcome with required policy and integrity checks, otherwise 0.
Score state and answer correctness independently of one prescribed tool sequence.
The current demo requires exactly search, quote, book; equally valid alternatives should not fail merely for taking a different permitted path.
Keep necessary restrictions, such as obtaining required confirmation before a mutation, as explicit policy checks.
Reward an accurately established no-match result when no eligible vehicle exists.

Add adversarial controls for no-op on a solvable task, fabricated success, wrong vehicle or dates, incorrect total, duplicate bookings, forbidden mutations, false no-match, and budget exhaustion.
Keep error categories as diagnostics instead of inventing dense reward bonuses immediately.
Log tokens, tool calls, and policy turns, but defer efficiency penalties until correctness learning works.

Acceptance: known valid alternate solutions pass; each negative control fails; repeated scoring is deterministic and leaves state untouched.

### 3. Build a small, split task distribution

Proposed home: `expander/rl/tasks.py` and versioned JSONL manifests under the selected run directory.
For Wednesday, first prove generation and split enforcement with a small checked manifest, for example 24 training, 12 development, and 12 held-out instances.
Once that path works, use 200 training, 40 development, and 40 held-out instances as an initial training-pilot target.
These are proposed engineering sizes, not a claim of statistical sufficiency or completion of Hans's two-benchmark evaluation.

Include single bookings, unavailable dates, budget boundaries, and batch requests with several independent bookings or comparisons.
Batchable work matters because the present search already returns the cheapest eligible vehicle first, and the demo prompt specifies the solution steps.
Those six tasks alone offer little opportunity to demonstrate a PTC advantage.
Add bounded loops and local aggregation to the interpreter only where an explicit task requires them, with a total iteration budget and tests for unsupported syntax.
Do not change benchmark policies just to permit batching.

Validate solvability with reference actions and an independent checker before publishing each task instance.
Freeze splits by underlying scenario family and database seed before rollout generation; paraphrases or identity changes of the same scenario stay in one split.
Hold out some constraint combinations and batch sizes and report those separately from within-family generalization.
Store task, schema, snapshot, generator, verifier, and split hashes.
Use natural user goals without exposing backend answers or step-by-step tool instructions.

Acceptance: every task has a checked feasible outcome or checked no-match outcome, split lineage has no overlap, and each episode can be reconstructed from its manifest.

### 4. Connect one trainer and prove the data path

Proposed home: an optional `training/` package with pinned dependencies and a runnable configuration.
Keep training dependencies separate from the existing workbench installation.
Use the lab's existing trainer if one is already established; otherwise start with TRL GRPO and its stateful environment support.
TRL documents per-rollout environments, custom rewards, and custom rollout functions in its [GRPO trainer documentation](https://huggingface.co/docs/trl/grpo_trainer).
Use verl only if existing lab infrastructure or a measured scale requirement warrants it; its [Agent Loop](https://verl.readthedocs.io/en/latest/advance/agent_loop.html) supports custom multi-turn trajectories and explicit response masks.

First select an available open-weight instruction checkpoint with a compatible tool chat template and enough code ability for the chosen interpreter.
Pin its revision and tokenizer along with the trainer version.
Confirm available GPU memory, context length, rollout concurrency, and training ownership before fixing model size.
Grok or another closed model can generate examples or serve as a baseline; its saved completions do not provide the trainable policy weights needed for this experiment.

Sample fresh rollouts from the policy being optimized.
For GRPO, all completions in a comparison group must start from the same task and environment state, including any fixed user-simulator configuration.
Record policy-generated token IDs, generation settings, rollout log probabilities as required by the trainer, and masks excluding tool outputs and simulator turns from the policy loss.
Do not substitute teacher traces or recorded replays for on-policy samples.

Start with four completions per prompt as an engineering configuration and inspect within-group reward variation.
If all completions fail, inspect format and tool-use errors and consider a short supervised warm start from checked examples.
If all succeed, increase task difficulty; identical rewards provide no group-relative learning signal.

Acceptance on available approved compute: run 1-5 optimizer steps with finite loss, nonzero gradient on a batch with reward variation, save a checkpoint, reload it, and evaluate on untouched development tasks.
This proves the training path; it does not establish improved capability.
No new Thunder instance or local model workload is part of this plan's execution.

### 5. Close the specific diversity feedback

Change the deterministic email construction in `expander/retail_generation.py` to seeded combinations of domains, initials, separators, and optional numeric suffixes.
Keep uniqueness and original-record preservation checks.
Add a compact audit of domain shares, format shares, and collisions, and show several generated records across different scenarios.
Rebuild into a new versioned snapshot and rerun original-tool behavior checks.
This addresses Hans's concrete request and should not expand into a general schema-inference project before Wednesday.

## Wednesday evidence

The minimum deliverable is the tested episode/reward path, small checked split manifest, trainer configuration, and diversity correction.
An optimizer update is the stretch deliverable if checkpoint access and existing approved compute are available.
Show one real episode from reset to verified reward, including a failure that scores zero.
Show the split manifest and task variety, including a task with useful work inside a program.
Show the diversity correction with generated examples and checks.
If compute is available, show the actual optimizer log and reloadable checkpoint, clearly separating integration success from learning gains.
Otherwise show the tested environment and trainer configuration and name the precise outstanding checkpoint or compute dependency.

Record baseline success, invalid-action rate, policy turns, underlying tool calls, generated tokens, latency, and reward variation.
Compare direct tools and PTC on identical tasks and snapshots with matched underlying tool and token limits, while reporting policy-turn counts separately.
For a later learning claim, compare the frozen pre-training checkpoint with the trained checkpoint under the same action interface on untouched held-out tasks with repeated attempts and uncertainty estimates.
Keep the single-task tau-bench pilot as a compatibility regression rather than a PTC-efficiency result: it explicitly permits one tool call per program.

## Work outside the first RL milestone

Xuzhong's Day 1 through Day 4 generation remains a separate workstream.
Agree on a versioned bundle containing initial state, tools, visible request, hidden evaluator, per-day transitions, and provenance so it can plug into the same episode runner later.
Multi-day generation, another benchmark adapter, the full 40-query study, arbitrary Python, generic schema support, UI polish, and large-scale generation are not prerequisites for the first rental RL experiment.
The 40-query study remains a team commitment to resolve with Hans, not something this smaller pilot fulfills.

The practical Wednesday request to Hans is ownership of a first RL run, a checkpoint and existing GPU allocation, and agreement on the small task distribution and success criterion.
Ask the team which existing trainer to reuse before building a parallel stack.
