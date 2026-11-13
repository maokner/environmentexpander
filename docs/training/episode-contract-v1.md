# Episode and dataset contract v1

Status: proposed integration contract with a tested minimum retail validator.
The concurrent dataset generator need not change its native output format; publish this envelope beside its immutable artifacts or convert to it after generation.
No dataset is claimed to comply merely because a manifest can be constructed.

## Bundle envelope

Use UTF-8 JSONL, one task/action-interface row per line.
`schema_version` is `environmentexpander.episode/v1`.
Keep artifacts inside the bundle using relative paths and SHA-256 of exact file bytes, so relocation preserves validation.
This byte digest is distinct from `retail_ptc.state_hash`, which hashes a particular sorted JSON serialization.
Store and check both; do not substitute one for the other.

Required fields enforced by `training/contract.py`:

| Field | Meaning |
| --- | --- |
| `environment` | `retail-ptc-v1` for the existing derived original tau-bench scenario only. |
| `task_id` | Stable task identity, shared across direct/PTC rows. |
| `lineage_id` | Parent scenario family, including identity changes, paraphrases and related seeds. |
| `split` | `train`, `dev`, or `test`, assigned before trajectory generation. |
| `seed` | Integer generation/reset seed. |
| `mode` | `direct` or `ptc`; action interfaces share task and initial state. |
| `generator_revision` | Generator code/content revision, including uncommitted patch digest if relevant. |
| `tool_revision` | Pinned original tool code revision. |
| `verifier_revision` | Trusted checker code/content revision. |
| `artifacts` | Exactly `initial`, `scenario`, `tools`, `policy`, `verifier`, each with `path` and `sha256`. |

Retail artifacts correspond to `initial.json`, `scenario.json`, `tools.json`, `policy.md`, and a trusted verifier specification or source artifact.
`scenario.json` retains `initial_hash`, `checkout`, user identity, visible request, source revision and adaptation metadata required by the existing Episode.
Replace machine-specific checkout paths only through a trusted resolver that verifies the tool revision.
Never expose the scenario file wholesale to a policy.
The optional adapter does not invoke manifest validation automatically; the trusted caller must validate before constructing it.
The verifier artifact is for publisher integrity and trusted evaluation, not a worker mount.

`validate_splits` rejects duplicate task/mode rows, cross-split lineage overlap and identical initial-byte hashes across splits.
It is a conservative guard; it does not detect semantic duplicates or infer lineage automatically.
The publisher must also verify paired modes have identical task state, tools, adapted policy, simulator, verifier and limits.

## Required publisher metadata before a real run

The minimum executable validator does not check every field below.
Treat this as an acceptance checklist for the dataset publisher and trainer integration, rather than a claim of a complete schema implementation.

- `benchmark`: repository, release, full commit, task/split IDs, language pack, data digests, license, and explicit custom-policy changes.
- `generation`: gateway model identity, prompt/config digests, code seed, source snapshot, validation report, generator-owned versus code-owned fields, and parent lineage.
- `review`: pending/rejected/approved, reviewer, snapshot digest, timestamp and durable approval evidence.
- `reference_replay`: known-solution identifier, initial/final digests, checker verdict and trace, labeled as replay.
- `fresh_solver_check`: distinct post-review reference-model identity/config, frozen snapshot digest, review evidence, seed, trace, checker verdict and all attempts.
- `limits`: policy turns, underlying calls, per-program calls/iterations/source/nodes, wall time, memory, output bytes, transcript bytes and policy-token budgets.
- `user_protocol`: deterministic simulator version and initial state, or pinned simulator model/settings and recorded outputs.
- `reconstruction`: schema/runtime versions, initial state and schema files, initialization actions, tool code revision, dependency lock, container digest, and frozen clock.

`require_training_evidence` additionally enforces recorded Matt approval and fresh-reference-model success against the current initial-byte digest and `bundle_sha256`.
`bundle_digest` binds all five artifacts, task lineage/split/seed, and declared generator/tool/verifier revisions.
Replay alone does not pass this gate.
It checks metadata assertions, not identity authentication or chronology; only the trusted publisher may populate review/solver evidence after actual review and execution.
A generator must not write its own approval.
Policy, tool, scenario, verifier or declared revision changes invalidate recorded approval and solver evidence.
The production publisher must additionally authenticate the reviewer and verify execution evidence.
No solver should run before the review gate even for candidate datasets.
This helper validates training admission; it does not launch or authorize a solver.

AppWorld and tau2 2.0 need distinct environment IDs and validators after selection.
Do not silently put their artifacts into `retail-ptc-v1`.
The common envelope can remain v1 if a registered adapter defines the additional state, simulator and scoring fields explicitly.

## Rollout interface

`reset(task_id, seed, mode)` resolves a trusted bundle and creates fresh private state.
It returns only the visible instruction, policy and permitted tool/action schema.
`step(action)` executes one decision and returns a bounded observation and termination flag.
Invalid actions consume a turn; exhaustion, crashes, timeout and truncation end as failure.
`finalize()` runs the hidden checker once on immutable captured state/trace and produces diagnostics outside the observation channel.
`close()` destroys private state in success, error and cancellation paths.
The optional in-memory retail adapter has reset/step/result and no external resources; a production worker still needs explicit close and supervisor cleanup.

Retail actions use the existing Decision fields `kind`, `tool`, `arguments`, `code`, `message`, `order_ids`, and `refund_total`.
Kinds are `tool`, `program`, `message`, and `finish`.
Direct mode allows tool actions; PTC mode allows program actions; both allow separate confirmation and final messages.
Count each inner tool call against the common episode budget, including calls before a program fails.
Variables reset between retail programs.
Preserving Python variables in AppWorld is a different benchmark semantic that must be documented and matched across comparisons.

The local adapter serializes decisions as assistant text and environment replies as user text, including tool observations.
This is an explicit JSON-action protocol, not native chat function calling.
A trainer using native tool messages must convert to the selected checkpoint's tool-call grammar with call IDs and a matching template, and prove semantic round trips.
Do not mix the two formats under one dataset version without an explicit protocol field.

## Trajectory and SFT records

Each trajectory records contract version, task/lineage/split/mode, rollout ID, group ID, artifact digests, actual policy checkpoint/revision, seed, simulator state, generation config, termination reason, all actions/observations, final-state digest, hidden checker report, reward, usage and timing.
Keep hidden fields in a separate evaluator log, never in model-facing `messages`.
Record whether every assistant span is model-generated, a scripted reference, or a deterministic renderer.
Retain failed attempts in the audit log even if a separate SFT admission process excludes them.

SFT exports conversational `messages` and, for native calls, `tools` plus call IDs.
Use assistant-only token labels and preserve tool outputs and simulator turns as context with zero loss.
Teacher identity and generated environment approval remain provenance columns, not policy observations.
The six existing pilot candidate conversations require format conversion and rendered-answer review; they are not automatically SFT-ready.

RL records additionally require actual prompt/response token IDs, generated-token mask, policy version, required rollout log probabilities and tokenizer/template hashes.
A policy-turn mask is insufficient for token-level loss.
A fake-policy test cannot validate tokenizer behavior or prove that a trainer used these masks.
Never relabel saved teacher traces or known-solution replay as fresh on-policy rollouts.

## Reproducibility

Freeze the bundle and review evidence before reference testing.
Capture application commit plus dirty patch digest, upstream tool commit, Python/runtime/dependency lock, image digest, all seeds and RNG states, checkpoint/tokenizer/template revisions, dtype and decoding settings.
A resume checkpoint includes optimizer/scheduler state, policy/adapters, trainer counters, sampler position and RNG state; an inference-only weight export is insufficient for exact resume.
Verify checkpoint reload and deterministic environment replay separately from fresh stochastic solver attempts.
