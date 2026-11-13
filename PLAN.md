# EnvironmentExpander plan

## Status and next step

November 13: the gateway now supports `deepseek-flash`, and two model-written environment expansions are staged for Matt's review.
Retail adds six customers and twelve orders; airline adds six customers, six flights, and six reservations.
Both pass upstream schema and custom consistency checks, with original records and selected source training tasks preserved.
Reference replay, fresh solving and training remain pending approval.
The earlier six-task gateway rental pilot passed execution checks, but used deterministic environment expansion and DeepSeek-written solutions.
See [the interactive evidence demo](demos/hans-update/README.md), [environment generation](docs/deepseek-environments.md), and [training investigation](docs/training/decision.md).
The current training work is an optional tested scaffold and framework investigation, authorized on November 13 after the earlier deferral.
Next: inspect and approve the frozen environment outputs before any separate reference-model tests.
The November 11 presentation work below is retained as historical context.

The November 11 walkthrough now includes a real-tool PTC adaptation alongside the source benchmark and diversity audit.
It gives one generated customer twelve mixed-status orders and compares direct tool calling with model-written programs on identical starting state.
Both fresh Grok attempts passed, cancelled six pending orders after confirmation, and reached identical final state.
The complete PTC attempt includes an initial unsupported-method error and its recovery; it is not hidden or replaced by a scripted solution.
The page provides comparison charts, generated code, underlying tool traces, before/after records, provenance downloads, and deterministic replay for both modes.
See [the retail PTC runbook](docs/retail-ptc.md) for measured results, the explicit policy adaptation, reproduction, and the Wednesday presentation sequence.
Next: add checked derived scenarios and repeated attempts before drawing broader PTC performance conclusions.

For the November 11 meeting, use the real tau-bench retail task and expanded environment as the presentation, with diversity as a primary acceptance criterion.
The user explicitly deferred the proposed rental RL runner, new reward functions, and training integration; the subsequent PTC adaptation uses execution checks only.
The task, policy, tools, and original records remain unchanged; generation produces a new versioned snapshot for inspection and execution.
Generator v3 adds six email domains and eight name-derived formats with optional random suffixes, balanced geographic and payment-profile coverage, and the existing novel-basket generation.
The new snapshot is `runs/benchmark-retail-114-v3-diverse`, with 500 added users, 1,000 novel and distinct baskets, all 452 source geographic groups, and no new email collisions.
All 1,373 original-tool probes pass, and a fresh expanded-condition Grok run completed the original task with eight tool calls and zero tool errors.
The original baseline is explicitly reused after exact input comparison, and v2 remains unchanged as the previous snapshot.
The benchmark page leads with diversity metrics, original-versus-added distribution charts, and generated customer/order examples linked to actual SQLite records.
See [the benchmark case report](docs/benchmark-case.md) for the current snapshot and reproduction steps.
The earlier [RL implementation plan](docs/wednesday-rl-plan.md) is deferred background, not the current scope.
Paper reading and comparisons are being handled in a separate chat.

The product expands existing SQLite databases through a guided browser workflow or a saved JSON recipe.
The UI has four steps: upload a database, choose tables and new row counts, review generation settings, and download the result.
Optional model suggestions preserve the user's chosen table sizes and require review before generation.
Advanced field generators, rule parameters, missing-value injection, and recipe controls are available without crowding the initial workflow.

The current implementation includes:

- SQLite inspection with unique fields, nullable fields, and explicit or implicit foreign-key targets.
- Field generators, six rule templates, and a shared versioned recipe contract.
- Grok as the default model backend, with an explicit Claude option and no automatic fallback.
- Seed-preserving expansion, bounded retries, hard audits, semantic samples, and exact mess manifests.
- Recipe export, result downloads, local draft/result restoration, and observable background jobs.
- Reproducible examples, a standalone HTML presentation, and an optional LAN user service.

For the November 9 demo, the priority was a fixed car-rental PTC workflow rather than integration with another project or generalization to unfamiliar schemas.
The `ptc-demo` command expands the vehicle inventory, initializes valid booking history, and executes six tasks through real availability, quote, and atomic booking tools.
Grok generated all six programs in `runs/ptc-live`; all passed independent outcome checks and rejected the no-op control.
Saved-program replay in `runs/ptc-demo-today` also passed all six.
See [docs/ptc-demo.md](docs/ptc-demo.md) for the walkthrough and commands.
Passing model trajectories are exported as training candidates with explicit provenance; final responses are rendered from execution results.

The November 10 localhost site at `/ptc.html` can replay each saved program, inspect tool outputs and persisted bookings, explore the source records, and download traces.
Start it with `expander serve --port 8766 --ptc-run runs/ptc-live`.
Each browser execution uses an isolated database copy and runs the independent verifier.

On November 10, we completed the first real benchmark pilot using tau-bench retail test case 114 at pinned revision `59a200c6d575d595120f1cb70fea53cef0632f6b`.
Independent Grok agent/user rollouts on original and expanded data both scored 1 with the official final-state checker.
Each used eight tool calls with zero tool errors and correctly cancelled two orders with $1,317.93 in refunds.
No-op and partial-cancellation controls scored 0 in both conditions.
Expansion grew the environment from 1,550 to 3,050 records while preserving every original record exactly.
The analysis page at `/benchmark.html` includes record-count charts, transcripts, database diffs, metrics, and deterministic saved-program replay.
The persistent user service listens on all interfaces at port 8766, with the LAN address `192.168.1.75` allowlisted.
Use <http://192.168.1.75:8766/benchmark.html> from another device on the LAN.
See [docs/benchmark-case.md](docs/benchmark-case.md) for the complete report and limits.

The analysis page now includes a searchable original/expanded SQLite browser, added-record filtering, record inspection with original content matches, and prominent downloads.
The expansion-quality audit finds 100% original preservation and zero invalid references, but only 384 distinct status-and-items signatures among 1,000 added orders, with 0% novel content.
It also finds 229 tracking identifiers reused across distinct orders, a realism defect from template cloning.
The page reports the 61.6% repeated-content rate and 8.4% status distribution distance separately from task success.

Generator v2 now composes new baskets from available catalog variants, assigns fresh customer/payment/tracking identifiers, and creates coherent payment, refund, gift-card, and shipment histories.
The new snapshot is in `runs/benchmark-retail-114-v2`; v1 remains unchanged in `runs/benchmark-retail-114`.
All 1,000 added baskets are novel and distinct under a product-and-option signature that ignores prices, IDs, status, and item order.
All original records are preserved, with zero reference or generated financial/shipment violations and zero reused tracking IDs.
Status, basket-size, and orders-per-user distributions match the seed exactly; product mix TVD is 4.1%.
All 1,373 original-tool behavior probes passed, including cancellations, returns, exchanges, and rejection of non-pending cancellations.
A fresh expanded-condition Grok rollout passed the official checker in 99.486 seconds; the unchanged original baseline rollout is explicitly reused.
The LAN service now serves v2, with a v1/v2 quality comparison and both snapshots selectable in the database browser.

Next: independently assess semantic realism and expand the evaluation beyond this single task before using the new records as training data.
This is one unique task with two conditions, not completion of the 40-query evaluation or evidence of unfamiliar-schema generalization.

## Boundaries

- General expansion copies tool definitions and docs unchanged; service implementations are not imported or executed.
- The separate fixed car-rental PTC demo executes its own three tools through a bounded Python interpreter with independent outcome checks.
- SQLite constraints remain enforced; model-written executable code or SQL is never accepted.
- Semantic review samples at most 30 rows per rule and does not repair records automatically.
- Capacity checks are grouped totals; temporal overlap needs a specialized future template.
- Cyclic table dependencies and BLOB-valued samples are unsupported.
- Structured fields are generated independently; text receives the candidate row as context.
- UI uploads are limited to 20 MB, and the source must be a standalone SQLite snapshot.
- Fresh model output can vary; model responses are logged but not cached.
- Background jobs do not survive server restart.
- Complex domain constraints may require custom recipe settings before a build can succeed.

## Remaining work

The general expansion items below are deferred while the real benchmark expansion and diversity presentation are the priority.

- [ ] Add dependent generators for correlated structured fields and temporal inventory.
- [ ] Define a harness contract for executing service behavior tests.
- [ ] Add model response caching and durable resumable jobs.
- [ ] Extend supported mess kinds while retaining exact change accounting.
