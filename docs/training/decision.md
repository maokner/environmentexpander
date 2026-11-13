# Training decision and meeting handoff

Prepared November 13, 2026.
This is an authorized parallel investigation; the deferred Wednesday plan remains historical.
No weights were trained, no solver was called, and no compute was provisioned.

## Decision

Reuse the lab's trainer if the team identifies a maintained installation and owner.
Otherwise use TRL for a supervised warm start and the first on-policy GRPO experiment, behind the repo's episode contract.
Keep benchmark choice open between AppWorld and the pinned tau2 repository release described in [the interface investigation](benchmark-interfaces.md).
The existing original tau-bench retail adapter is a local integration test, not evidence that either candidate benchmark is integrated.

The [November 11 meeting, 13:23-13:57](https://notes.granola.ai/d/514e3b79-b4a8-4d93-a58d-3f10b4299f4e) says to reuse existing training frameworks and investigate before Friday.
That passage names no trainer or GPU allocation.
Repository inspection found no trainer configuration or dependencies either.
These findings do not establish what the lab uses elsewhere.

TRL provides SFT with conversational data and assistant-only loss; its current documentation requires generation markers in the chat template.
This fits checked teacher examples without building an optimizer stack ourselves.
[Official SFT documentation](https://huggingface.co/docs/trl/sft_trainer).

For GRPO, TRL offers per-rollout environment factories and a custom rollout function returning token IDs and log probabilities.
The custom rollout API is experimental, so pin and test the exact revision before training.
Use a custom multi-turn loop for this repo's JSON decisions and user confirmations; do not assume native tool calling preserves that protocol.
[Official GRPO documentation](https://huggingface.co/docs/trl/grpo_trainer).

Use verl instead if the lab already has it or needs distributed rollout serving and weight synchronization.
Its Agent Loop accepts a custom interaction loop and returns prompt/response IDs plus a response mask separating generated tokens from tool observations.
It still needs our reset, confirmation, verifier, and isolation code.
[Official verl Agent Loop documentation](https://verl.readthedocs.io/en/latest/advance/agent_loop.html).
OpenEnv is a possible environment transport, not a replacement for the trainer or an OS security boundary.
Do not add another service before the selected benchmark needs it.

## Data workflow and evidence gate

1. DeepSeek through the gateway generates candidate environment variations or expansions, replacing Grok in that generation role.
2. Code validates schema, references, financial consistency, seed preservation, task constraints, provenance, and diversity.
3. Matt inspects the generated outputs and explicitly deems the environments good.
4. Only then run separate reference-model tests against frozen, approved snapshots.
5. Admit checked, split-safe trajectories to SFT; run fresh policy rollouts for RL later.

Store review status and the reviewed snapshot digest in the bundle.
Any environment change invalidates approval and downstream solver evidence.
The generator's assertions, including its own proposed solutions or correctness reviews, are not independent correctness evidence.
Replay of a known reference solution checks execution compatibility and reconstruction.
A fresh reference-model solve checks whether an independent solver can still complete the task without seeing that solution.
Report both separately, including every failed attempt and selection rule.
Neither implies broad solvability, held-out generalization, or learning.

The six-task gateway pilot used deterministic environment expansion and DeepSeek-written solutions.
It did not demonstrate DeepSeek-generated environment expansion.
Its six passing fixed rental tasks and six candidates prove only that small solution-generation path; rendered final answers need provenance labels before SFT use.
No reference-model run was started by this thread.

## SFT before RL

Use checked training-split traces to teach the selected action grammar, confirmation behavior, and permitted interpreter subset if the initial policy cannot produce useful rollouts.
Do not train on fabricated reasoning or label deterministic renderer text as model-generated.
Teacher traces are supervised data, not on-policy RL samples.
Start GRPO only after a frozen pre-training evaluation and a batch containing reward variation.
Use four independent completions starting from identical task state per group as the pilot proposal.
All-failure groups call for inspecting parsing, solvability and task difficulty; all-success groups need harder tasks.
Keep reward binary initially, with failure categories as diagnostics rather than bonuses for matching a preferred sequence.

Choose a tool-capable open-weight instruction checkpoint with compatible licensing, tokenizer, code ability, context length, and supported generation backend.
Qwen3 dense is a candidate family, with size deferred until existing GPU capacity is known; this is not a claim that a particular size succeeds here.
Pin weight and tokenizer commits, template bytes, thinking mode, EOS/stops, dtype and generation settings.
The model card provides tool-use guidance; confirm behavior on the selected checkpoint rather than copying automatic device selection from examples.
[Official Qwen3 model card](https://huggingface.co/Qwen/Qwen3-8B).

SFT must render the exact selected template, with assistant loss masks covering generated decisions and final answers only.
Mask system, user, tool and deterministic simulator text with -100 labels.
Inspect token spans on real multi-turn examples, including tool calls, confirmation turns, special tokens, and truncated examples.
Disable packing initially; drop or explicitly handle overlength samples instead of silently cutting required confirmation.
For RL, record actual sampled IDs, policy version and required rollout log probabilities; mask environment tokens out of the policy loss.
Never recover token spans by retokenizing concatenated text without a token-boundary check.
Appending observations must preserve the previously rendered prefix.
[Official chat template guidance](https://huggingface.co/docs/transformers/chat_templating_writing).

## State, sandbox and reward

Create a fresh private state for every rollout, including each member of a GRPO group.
Reset authentication, inspections, confirmation, tool trace and local program variables along with the database.
Never share a writable snapshot or an AppWorld server between live episodes.
The added retail adapter does this in memory for trusted local tests and uses the existing exact outcome checker only at termination.
It is not registered directly as a trainer tool object because public reset/result methods must never become policy-callable tools.

Keep the bounded AST interpreter for the existing retail experiment.
It currently caps source at 12,000 characters, AST at 500 nodes, each program at 32 tool calls and 200 iterations, and checks a two-second interpreter deadline.
Retail adds 64 underlying calls, 48 policy turns and a 32,000-character observation limit.
The deadline is cooperative and cannot interrupt a blocking tool; process isolation and a parent deadline remain necessary.
Program failure can follow partial mutations, so keep those mutations and calls in the trace rather than pretending the action was atomic.
Enforce total transcript/token and byte budgets before training; the current adapter does not supply those protections.

Run each environment worker as a separate unprivileged container with no host credentials, Docker socket, training weights, verifier files or arbitrary host mounts.
The policy process remains outside; it sends bounded action JSON to the worker.
Use a read-only root, private limited tmpfs, dropped capabilities, no-new-privileges, default seccomp, PID/CPU/memory limits and disabled external networking.
Docker supplies namespaces and cgroups but requires deliberate configuration.
[Docker security](https://docs.docker.com/engine/security/), [resource limits](https://docs.docker.com/engine/containers/resource_constraints/), [network isolation](https://docs.docker.com/engine/network/drivers/none/), [seccomp](https://docs.docker.com/engine/security/seccomp/).

The command builder in `training/sandbox.py` records that proposed profile, pins an image digest and disables image pulls.
It does not implement the worker or launch a container.
The parent still needs bounded streaming I/O, a wall deadline, process/container kill and removal on timeout or cancellation, crash accounting, and cleanup tests.
A subprocess alone does not deny filesystem or network access.
For arbitrary Python, including AppWorld coding, require the tested container boundary; consider gVisor or a microVM for hostile workloads after checking compatibility.
Do not represent AST restrictions as a general Python sandbox.

Evaluate hidden expected state in a trusted verifier process after termination.
Never send hidden gold actions, expected IDs/refunds, checker diagnostics, reference solutions or database paths to the policy.
Keep verifier code and inputs out of a worker that executes arbitrary model code.
The current retail checker constructs expected state on a copy, but reuses original mutation tools, so it is not a wholly independent implementation.
Add independent refund/accounting invariants and negative controls for no-op, forged success, wrong customer, missing confirmation, wrong reason, partial cancellation, duplicate mutations, unrelated-state changes and limits.
The synthetic tests cover a subset, not a security audit or validation of the original benchmark tools.

## Evaluation, compute and next steps

Freeze scenario lineage and train/dev/test before generating trajectories.
Keep paraphrases, identity swaps, related seeds and direct/PTC versions in one split.
Hold out scenario families and constraint combinations as well as random instances.
Public benchmark exposure in pretraining is a contamination risk that split hashes alone cannot remove.

Compare direct and PTC on paired initial hashes, task/policy versions and seeds, matching total underlying tool calls and token budgets.
PTC policy turns and inner tool calls are distinct metrics.
Report terminal success, policy violations, invalid actions, tool/program errors, truncation, timeouts, tokens, latency, wall time, memory, and per-group reward variance.
For learning claims, compare frozen initial and trained checkpoints on untouched tasks with repeated attempts and task-level confidence intervals.
Keep official benchmark scores separate from adapted-policy experiments.

Full mixed-precision Adam training often needs roughly 12-20 bytes per parameter before activations, depending on precision, optimizer and sharding; this is an engineering estimate, not a GPU reservation.
Rollout weights, reference weights if used, KV cache, context length and concurrency add substantial memory.
LoRA/QLoRA reduces trainable-state memory but does not remove rollout memory or backend compatibility requirements.
Request the existing GPU type/count/VRAM, context target and rollout budget before selecting size, quantization, FSDP or a serving backend.
No Apple MPS workload or Thunder instance creation is authorized by this plan.
All current checks use synthetic Python objects with no model runtime.

Next owners and acceptance:

1. Dataset thread: generate DeepSeek environment candidates, run code checks, and present snapshots to Matt for review.
2. Matt/team: select AppWorld or pinned tau2, identify the lab trainer/owner and existing GPU allocation, then approve environment snapshots.
3. Integration owner: implement the selected benchmark worker and custom rollout loop, pin dependencies in a separate Python 3.12/3.13 environment, and pass lifecycle/security tests before any model run.
4. After review: replay reference solutions and separately run fresh reference-model solves, preserving failures and provenance.
5. With approved training compute: verify actual template masks, run 1-5 optimizer updates with finite loss and nonzero gradients on reward-varying data, save/reload weights plus optimizer/RNG state, then evaluate untouched dev tasks.

No change outside this thread's ownership is required for the current scaffold.
The public prompt now comes from `expander.retail_ptc.episode_prompt(root, mode)` in both runners.
An equivalence test prevents the optional adapter from developing a different action protocol.
Approval and fresh-solver assertions now bind the full artifact manifest and declared revisions through `bundle_sha256`.
Reviewer authentication, chronology and solver evidence verification still belong to a trusted production publisher.
