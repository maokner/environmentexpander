# Retail programmatic tool calling

Open [the PTC walkthrough](http://192.168.1.75:8766/benchmark.html#retail-ptc) on the LAN.
It sits alongside the existing diversity audit and unchanged original benchmark run.
This is an explicitly labeled adaptation of tau-bench retail task 114 using the original tools and expanded v3 records.
It is not an official tau-bench score or a training result.

## Scenario

The generated customer Liam Martin asks to cancel every pending order, with the reason ordered by mistake, leaving other orders unchanged.
The preparation adds twelve orders to his previously empty account: six pending, three delivered, two processed, and one cancelled.
The baskets reuse catalog-valid generated orders, with correctly linked ownership, payment/refund histories, and fresh shipment tracking.
These extra records make the expanded data relevant to the customer's workload; they are not additional claims of basket novelty.
Every original benchmark record is preserved, and the source v3 snapshot is unchanged.
The twelve orders and new account links exist only in the derived scenario snapshot.

The original one-tool-per-turn policy rule is replaced by permission to execute sequential calls inside a bounded program.
Both modes use that same adapted policy.
Authentication, account isolation, inspection before cancellation, and explicit confirmation of all order IDs and the cancellation reason remain required.
Only four original tools are exposed: email authentication, customer details, order details, and cancellation.
The model receives the natural request, policy, schemas, action format, and conversation, without the expected order list or a prescribed solution sequence.
A deterministic customer confirms a complete, inspected proposal containing the order IDs and reason, or asks the agent to clarify.
This avoids a separate model-driven user simulator as a source of variation between modes.

## What the model actually did

Direct calling used one original tool call per policy turn to authenticate, inspect the account and orders, then cancel after confirmation.
PTC used a program to inspect and filter orders, requested confirmation as a separate message, and used another program to cancel the approved orders.
The first PTC program called an unsupported method and failed after authentication.
The model saw that error, corrected its program, and completed the request.
That failed attempt, repeated authentication call, latency, and token usage are included in the result.

Both fresh Grok runs reported model identity `grok-4.7-build`.
Both reached the exact same final database state, cancelled six correct orders, and refunded $12,809.02 to the original credit card.
No other records changed.

| Recorded measurement | Direct tools | PTC |
| --- | ---: | ---: |
| Policy turns / CLI requests | 22 | 5 |
| Provider-reported model calls | 22 | 6 |
| Underlying tool calls | 20 | 21 |
| Program execution errors | 0 | 1 |
| Tool errors | 0 | 0 |
| Reported tokens, including cached input | 495,261 | 134,314 |
| Reported output tokens | 8,375 | 8,606 |
| Wall time | 130.043 s | 115.845 s |
| Provider-reported cost | $0.248746 | $0.070920 |

Policy turns count requests made by this runner; provider call counts include calls reported internally by the subscription CLI.
In this PTC attempt the provider reported two calls during the first request.
This is one attempt per mode, with matching starting hashes, policies, execution limits, and reported model identities.
The runs overlapped, so wall time can include provider contention and is descriptive rather than a controlled speed estimate.
The recorded costs describe provider usage, not a claim about subscription billing.

## Walkthrough for Wednesday

1. Start with the real source task, then show the expanded environment's email formats, customer profiles, and basket diversity.
2. Open the PTC section and explain why this customer's extra mixed-status orders require useful filtering and iteration.
3. Read the successful discovery program and expand its actual tool calls and compact result.
4. Show the separate confirmation message and customer reply before the mutation program.
5. Inspect the six before/after order records and replay the saved execution on a fresh copy.
6. Switch to direct tools and compare the actual policy-turn, tool-call, token, and timing charts.

The replay makes no model calls and is labeled accordingly.
It reexecutes saved decisions, including the initial failed PTC program, then checks observations and final-state equality against the recorded run.
It never changes the source snapshot or recorded final state.

## Implementation and limits

The interpreter enables bounded loops, comparisons, local numeric accumulation, list append, dictionary get, length, and rounding only for this adaptation.
Existing rental and original benchmark calls retain the strict interpreter defaults.
Imports, arbitrary Python methods, comprehensions, while loops, eval, and exec remain unsupported.
Each program is limited to 12,000 characters, 500 AST nodes, 200 loop iterations, 32 tool calls, and a two-second interpreter deadline.
Each episode has 48 policy turns and 64 underlying tool calls; program results are limited to 32,000 JSON characters.
The four original tools run synchronously against an isolated in-memory copy of the data.
The deadline is checked between interpreter operations, not as a mechanism for interrupting a blocking external API.

Outcome inspection compares the entire resulting database to the expected original-tool outcome and checks the model's structured final order IDs and refund total.
These are execution checks for this derived scenario, not an RL reward function.
Natural-language phrasing is not independently graded.
Source policy differences and all failed executions are retained in the downloadable artifacts.

## Reproduce

The current artifacts are under `runs/benchmark-retail-114-v3-diverse/ptc-comparison`.
Choose a new output directory for a new experiment; existing attempts are never overwritten.

```sh
.venv/bin/python -m expander.retail_ptc prepare --output runs/retail-ptc-new
.venv/bin/python -m expander.retail_ptc run --output runs/retail-ptc-new --mode direct --backend grok
.venv/bin/python -m expander.retail_ptc run --output runs/retail-ptc-new --mode ptc --backend grok
.venv/bin/python -m expander.retail_ptc replay --mode ptc
.venv/bin/python -m expander.retail_ptc replay --mode direct
```

The two run commands make fresh remote model calls through the selected subscription CLI.
Preparation and replay make no model calls.
The website reads the `ptc-comparison` subdirectory of the configured benchmark run.
Reports contain the actual decisions, code, tool traces, model usage, input/final hashes, confirmation history, and record changes.

The next PTC experiment should add more checked derived scenarios and repeated attempts before making a performance claim.
Training remains a later step once that task set and execution interface are useful.
