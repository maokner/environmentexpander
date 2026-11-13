# First real benchmark case

For the subsequent model-written program execution and direct-tool comparison, see [the retail PTC runbook](retail-ptc.md).
It is a separately labeled derived scenario on the same page; the source benchmark below keeps its original task and policy.

Open <http://192.168.1.75:8766/benchmark.html> from another device on the same LAN.
On the server itself, <http://localhost:8766/benchmark.html> also works.
The site runs under the enabled `environmentexpander.service` user service and restarts after process failure.

## Current version: generator v3

The November 11 presentation uses the real tau-bench retail task described below, with data in `runs/benchmark-retail-114-v3-diverse`.
The task asks the agent to cancel all pending orders for an existing customer.
Original task instructions, policy, tools, and all 1,550 seed records are retained.
The expanded snapshot adds 500 customers and 1,000 orders, for 3,050 records including the unchanged 50-product catalog.
No new reward function or training runner was added.

The added customers cover six domains and eight name-derived email formats, including initials, reversed names, underscores, and addresses with no numeric suffix.
Numeric suffixes are optional random values rather than row indexes.
All email addresses are unique across the original and added cohorts.
These synthetic addresses are data only; no email is sent.
The balanced email-domain and format quotas demonstrate coverage, not real-world frequency estimates.

Address profiles and payment profiles are sampled without replacement to preserve all 452 source city/state/ZIP groups and the source payment-type counts.
Names are recombined from the 30 first names and 30 last names already present in the seed.
There are 383 distinct full-name combinations among the added customers.
This adds combinations within known categories rather than new names, locations, or product types.

All 1,000 added baskets are distinct product-and-option combinations absent from the seed, excluding IDs, prices, status, and item order from the novelty measure.
Status, basket-size, and orders-per-customer quotas still match the seed exactly.
Product-mix TVD is 4.6%.
All 1,373 original-tool behavior probes pass, including cancellation, return, exchange, and rejected cancellation on non-pending orders.
These are data and service-compatibility checks, not additional model attempts.

Open `/benchmark.html#diversity` for the domain and format distributions and twelve selected customer/order examples.
Click a customer name or order status to inspect its actual nested record.
The examples are selected for coverage, not randomly sampled.
The searchable database browser and downloadable original/expanded SQLite snapshots remain available.
The page's headline statistics emphasize preservation, email variety, and basket variety; the existing official benchmark result remains in the execution section.

The original baseline is reused only after exact input-data comparison with v2.
A new expanded-condition rollout is recorded separately; inspect its report rather than treating a reused baseline or a replay as a fresh attempt.
That fresh Grok rollout completed successfully with eight tool calls and zero tool errors, cancelling the correct two orders and refunding $1,317.93.
It took 101.785 seconds and passed the existing official final-state check; both existing negative controls scored zero.
The v1 and v2 snapshots remain unchanged, and the current page links v2 as the previous version.

## Earlier version: generator v2

The previous snapshot is `runs/benchmark-retail-114-v2`.
The earlier cloning snapshot remains in `runs/benchmark-retail-114` and is selectable as **Expanded v1 (previous)** in the browser.
Both versions contain 1,000 users, 2,000 orders, and the unchanged 50-product catalog.

V2 composes new baskets from available catalog variants, using each variant's actual options and price.
It recombines customer names, keeps city/state/ZIP groups together, creates unique identities and payment methods, and assigns fresh order and tracking identifiers.
Payments equal item totals, cancellations refund the original payment method, and gift-card opening balances cover every transaction without an overdraft.
Processed and delivered orders have shipments covering their purchased items; pending and cancelled orders have no shipments.
The original records are unchanged, including pre-existing historical data.

Generation rejects any basket already present in the seed or the generated cohort.
This basket signature ignores IDs, prices, status, and item order, so changing those values cannot increase business-choice novelty.
Status, basket-size, and orders-per-customer quotas come directly from the seed.
Product choices use the seed's product frequencies, with a maximum permitted product-mix TVD of 10%.
Invalid references, changed seed records, financial/shipment errors, reused tracking IDs, or failed original-tool probes prevent publication of a generated dataset.

| Measurement | Cloning v1 | Catalog generation v2 |
| --- | ---: | ---: |
| Preserved original records | 1,550 / 1,550 | 1,550 / 1,550 |
| Novel basket combinations, ignoring IDs/prices/status/item order | 0% | 100% |
| Duplicate baskets beyond first occurrence | 62.0% | 0% |
| Legacy status-and-items duplicate rate | 61.6% | 0% |
| Tracking IDs shared across orders | 229 | 0 |
| Status TVD | 8.4% | 0% |
| Product mix TVD | 12.0% | 4.1% |
| Orders-per-customer TVD | 71.8% | 0% |
| Basket-size TVD | See saved quality report | 0% |

V2 passed 1,373 deterministic probes through the original retail tools: 423 pending-order cancellations, 373 returns, 373 exchanges, and 204 rejections of cancellations on non-pending orders.
These checks use generated orders and are not additional model attempts or benchmark cases.
The generator manifest, funding ledger, audit results, and probes are saved in `generation.json`.

A fresh Grok rollout on the v2 expanded environment scored 1 with the official final-state checker.
It made eight tool calls with zero tool errors, cancelled the two correct original orders, and recorded $1,317.93 in refunds.
The no-op and partial-cancellation controls both scored 0.
The run took 99.486 seconds and reported $0.154222 in model usage.
The original-condition baseline is reused from v1 after exact original-data equality verification; it is not a fresh baseline attempt.

This is improved recombination within the existing catalog, not evidence of new product types, richer task coverage, broad semantic realism, or post-training gains.
The next step is an independent realism review and additional benchmark tasks.

## Source and scope

This is [tau-bench retail test case 114](https://github.com/sierra-research/tau-bench/blob/59a200c6d575d595120f1cb70fea53cef0632f6b/tau_bench/envs/retail/tasks_test.py) from Sierra Research.
The pinned upstream revision is `59a200c6d575d595120f1cb70fea53cef0632f6b`.
Upstream is MIT licensed; its license is retained in the checkout and saved case artifacts.

The user is Yara Muller and wants all pending orders cancelled.
The user should disclose the reason only when asked, and the reason is ordered by mistake.
The agent must authenticate the user, inspect the orders, obtain confirmation, and cancel the two pending orders through the official tools.
We ran the task once on the original environment and once independently on an expanded copy.
This is one unique task toward the proposed evaluation, not two unique benchmark cases.

The runner uses the original task, retail policy, tools, user-simulation system prompt, and `Env.calculate_reward` implementation.
Grok subscription CLI calls replace the upstream model API transport for both agent and simulated user.
The agent produces bounded Python programs containing one tool call per turn, consistent with the retail policy.
The agent receives tool schemas, policy, and conversation history, but never gold actions or hidden user instructions.
Gold actions are available only to the verifier and the post-run analysis page.

## Archived v1 expansion method

The original JSON database has 500 users, 1,000 orders, and 50 products.
We import each dictionary as keyed JSON payloads in SQLite.
The existing expansion engine samples 500 additional user payloads and assigns new unique user keys.
A domain adapter assigns unique synthetic identities and initializes two linked order records per new user, using existing order templates and that user's payment method.
The expanded environment has 1,000 users, 2,000 orders, and the same 50 products.
All 1,550 original records are preserved exactly.
Both environments have zero missing order owners, customer-order links, and referenced products.

This adds unrelated customer and order records rather than harder requests or new product categories.
The selected customer's records and task are unchanged.
It is a fixed retail adapter, not a demonstration of unfamiliar-schema generalization.

## Archived v1 measured results

| Measurement | Original | Expanded |
| --- | ---: | ---: |
| Total records | 1,550 | 3,050 |
| Official final-state reward | 1 / 1 | 1 / 1 |
| Actual tool calls | 8 | 8 |
| Tool errors | 0 | 0 |
| Changed records | 2 | 2 |
| Refund total | $1,317.93 | $1,317.93 |
| No-op reward | 0 | 0 |
| One cancellation only reward | 0 | 0 |
| Wall time, including model calls | 115.000 s | 102.591 s |
| Agent model calls | 11 | 11 |
| Simulated-user model calls | 4 | 4 |
| Provider-reported total tokens | 316,739 | 315,897 |
| Provider-reported cost | $0.159715 | $0.157451 |

Each successful run cancelled orders `#W5056519` and `#W5995614`, with refunds of $243.62 and $1,074.31 to the original credit card.
No other records changed during either task execution.
Token totals include cached input as reported by the CLI and combine agent and user calls.
The runtime difference between two individual model runs is not evidence of an expansion-related speed improvement.
The generator backend reported `grok-4.7-build` in its usage logs.

The upstream checker replays gold actions into its own environment when computing reward.
The runner preserves actual rollout state around automatic termination scoring and uses a separate checker instance for the final measurement.
A regression test intentionally cancels with the wrong reason and verifies that termination cannot replace that failed state with the gold state.

## Using the site and interpreting the archived audit

Use **Browse expanded database** near the top of the page to inspect the actual SQLite payloads before task execution.
Switch database and table, filter original or added records, search, and page through the results.
Click a record ID to inspect the full nested record.
Added orders also show original orders with matching status-and-items content, which demonstrates template reuse without claiming exact source lineage.
Both original and expanded SQLite downloads are now near the top of the page.

The **Expansion quality** section computes exact preservation, relationship, diversity, and tracking checks from the saved databases.
The table below records the archived v1 audit; the current v2 results appear above and on the live page.
The statistics are downloadable as JSON.

| Expansion-quality measurement | Result |
| --- | ---: |
| Original records preserved | 1,550 / 1,550 |
| Invalid ownership, order, product, variant, payment, or shipment-item references | 0 |
| SQLite integrity and equality with benchmark JSON | Pass for both files |
| Distinct status-and-item signatures among added orders | 384 / 1,000 |
| Added orders with content not present in the original data | 0 / 1,000 |
| Repeats beyond the first occurrence of each added content signature | 61.6% |
| Largest repeated content group among added orders | 107 orders |
| Status total variation distance, original versus added orders | 8.4% |
| Tracking identifiers shared across distinct orders after expansion | 229 |
| Orders affected by shared tracking, including original orders | 849 |

An order content signature includes status and ordered items, including product, variant options, and prices.
It excludes order and customer IDs, addresses, payments, and shipment tracking.
Status total variation distance ranges from 0% for identical proportions to 100% for disjoint proportions.
Neither metric independently establishes semantic realism.
The snapshot preserves structure and the selected task outcome, but does not demonstrate novel order content.
Reused tracking IDs are a realism defect introduced by cloning templates.
These findings are reported against the frozen measured snapshot; correcting the generator should produce a new snapshot and a new benchmark run rather than silently changing this experiment.

Switch between **Original** and **Expanded** to compare the independent runs.
Expand program results to inspect real tool arguments and returned data.
Inspect the two record changes and the verifier controls alongside the conversation.
Press **Replay saved programs** to execute the saved model programs on fresh data and rerun the official checker without new model calls.
Replay retains the recorded user conversation and does not count as an independent model attempt.
The page also provides JSON reports, policy, and SQLite downloads.

## Reproduce

Install the optional benchmark import dependency:

```sh
uv pip install --python .venv/bin/python -e '.[dev,benchmark]'
```

Use the existing checkout in `runs/tau-bench-upstream` or clone and pin it:

```sh
git clone https://github.com/sierra-research/tau-bench.git runs/tau-bench-upstream
git -C runs/tau-bench-upstream checkout 59a200c6d575d595120f1cb70fea53cef0632f6b
```

Use a new output directory for a new experiment.
The two run commands make fresh model calls with the explicitly selected backend.

```sh
.venv/bin/python -m expander.benchmark prepare --output runs/benchmark-retail-new
.venv/bin/python -m expander.benchmark run --output runs/benchmark-retail-new --condition original --backend grok
.venv/bin/python -m expander.benchmark run --output runs/benchmark-retail-new --condition expanded --backend grok
.venv/bin/expander serve --host 0.0.0.0 --allow-host 192.168.1.75 --port 8766 --benchmark-run runs/benchmark-retail-new
```

Stop the existing service before manually binding its port, or use another port for that command.
The installed service configuration is in `deploy/environmentexpander.service`.
The current saved experiment is `runs/benchmark-retail-114-v3-diverse`; v2 and v1 remain in their earlier run directories.

## Limits and next step

Two successful executions of one task do not estimate benchmark-wide success, generalization, or post-training improvement.
The official reward validates database outcome; it does not independently judge every conversational policy requirement.
No independent judge model or post-training run was used.
The next evaluation step is selecting the remaining cases across two benchmarks, with repeated independent attempts and a separate assessment of policy compliance.
