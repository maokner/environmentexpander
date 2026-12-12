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

Reviewed behavioral coverage is now a release acceptance check, with seed-frequency targets, rare-case minimums and declared departures.
The full native tau² telecom document maps losslessly to SQLite, expands through the generic engine with nested bundles, and runs on the pinned native backend.
A held-out rule-discovery experiment found that raw model proposals never formed a valid recipe and needed review.
See [the November 19 acceptance notes](docs/acceptance-2026-11-19.md).

On November 20 the public homepage became a short progress summary since the November 16 meeting, and the previous long page moved to `/details.html`.

Recipes can now plant reviewed hidden rules with `conditional` generators.
The build proves each rule is planted at its declared rates, statistically discoverable from readable rows, and absent from agent-facing text, and it writes a private ground-truth manifest.
See [the November 25 hidden rules notes](docs/hidden-rules-2026-11-25.md).
On November 25 the public homepage gained the hidden rules results, and a read-only explorer at `/explorer/` now pages through six generated datasets with row links, live checks and the live hidden-rule audit.
On November 26 a `/walkthrough/` page began following that hotel build from seed and recipe through generation traces, rule planting, the audit and handoff, with a live rebuild.

On November 30 the local checkout was cleaned up after the cleanup was verified on a separate worktree.
Unreferenced run outputs and the superseded November 13 walkthrough moved to a quarantine folder outside the repository.
CI is green again after a lint fix in the discovery fixture builder, and the benchmark page no longer overflows at phone width.
The verification commands now lint the whole repository, as CI does.
Every model step now defaults to DeepSeek through the gateway, and the gateway refuses any other model before sending a request.
The November 30 retail release copies the seed's identifier formats, uses a reviewed DeepSeek name list and draws baskets from the whole catalog.
A lexical classifier and a blind DeepSeek judge can no longer tell its customers and orders from the seed's, while the November 18 and 19 releases were recognized every time.
A second November 30 build also passes new population gates: addresses spread over a reviewed DeepSeek list of 504 cities and 2,192 streets, counts vary like a real sample, and gift card balances are whole dollars.
See [the November 30 realism notes](docs/realism-2026-11-30.md).
The public homepage was updated for the November 30 meeting, and the explorer gained the release with identity checks.
On December 3 the retail release replaced the seed's placeholder identities with real-world ones from a reviewed DeepSeek vocabulary.
Every new full name, email and home address is unique, emails use real providers, and addresses use drafted real ZIP codes.
A DeepSeek reviewer flagged 2% of new customers as fake and all of the November 30 placeholder controls.
See [the December 3 realism notes](docs/realism-2026-12-03.md).

On November 25 Xuzhong described three layers of hidden information: task context, system rules and tool errors.
Our planted rules are the data half of the system layer, and the agreed merge is to make tools return outcomes driven by those hidden fields.
On December 11 ten agent-ready datasets were built under `runs/datasets-20261211` and `runs/telecom-native-20261211`, with `scripts/build_tool_datasets.py` and `scripts/package_telecom_release.py`.
They are four hotel builds (two rule sets, a weak-rate variant and a control), three Chinook music store builds (rules, weak rates, control), two Northwind wholesale builds (rules, control) and the expanded tau² telecom state.
The hotel, Chinook and Northwind builds ship callable agent tools from the new standard-library toolkit in `expander/toolkit/`, whose write tools draw outcomes from the same reviewed choices that planted the rules.
Packaging proves the rules hold in the agent-visible data, that simulated tool calls plant them again, and that controls show none of them.
The gateway client now paces requests and retries rate refusals, because the current key allows one request per minute.
Banking was dropped because its source is an ID-only projection, and airline because its generator is still the old model-written pilot.
The retail r6 release is blocked: its customers share ZIP codes far more often than the seed's (0.27 to 0.29 against 0.18), because the reviewed geography vocabulary lists at most 40 ZIP codes per city.
A payment defect in r6 was fixed on the way: orders now take their paying method from the wallet first and their status from seed orders paid that way, which brings payment source by status back to the seed.
`tests/test_seed_style.py::test_population_checks_pass_the_build_and_fail_a_tiled_seed_copy` fails for the same ZIP reason; it passed before only by a 0.001 margin at its fixed seed.

The ten datasets are public on Hugging Face under `mokner99/environmentexpander-*-20261211`, linked from the README.
Chinook and Northwind are MIT upstream, so every card now names its seed and ships the upstream license.
Each upload was downloaded again and matched its file hashes before the repository was made public; the receipts are in `runs/datasets-20261211/publication.json`.
The public repositories include `ground_truth/`, so the hidden rules can be looked up; future evaluation sets that must stay unseen need the ground truth in a separate private repository.
The next step is for Matt to post the links for Hans and Xuzhong.
Then redraft the retail geography vocabulary with more ZIP codes for large cities, rebuild r6 at 10,000 customers, the smallest size that meets the rare-history minimums, and add it with `scripts/publish_retail_release.py`.
After that, hand the ground truth to Xuzhong's task pipeline and make rule recommendation produce valid recipes without review, starting with the capacity template and fee sets that the model most often got wrong.
Then use the expanded snapshots with the task-generation pipeline and measure task coverage and solvability.
Review domain constraints and keep training and evaluation cohorts separate before using generated trajectories for training.

## Remaining work

- Add task profiles beyond cancellation and refund.
- Let the environment worker carry states above its 24 MB frame, or page them, so full-size retail releases run through the tau² worker.
- Replace US names for customers abroad in Chinook and Northwind with names that fit each country.
- Teach the recipe language the five discovery rules it cannot express, such as cross-table equality and per-group uniqueness.
- Add a telecom audit rule that rejects contact phones equal to another customer's line number.
- Generate telecom overage and fee items once usage events are modeled.
- Repeat the discovery experiment with a human reviewer and a second unfamiliar schema.
- Extend recipe validation for temporal constraints and cyclic table dependencies.
- Add durable workbench jobs that can resume after a process restart.
