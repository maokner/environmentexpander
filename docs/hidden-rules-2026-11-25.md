# Planted hidden rules, November 25

Hans asked on November 16 for hidden rules baked into the backends, and on November 20 for hidden-information scenarios beyond tool errors.
Xuzhong's pipeline covers tool-level hidden information, such as silent failures and rules with clues in tool output.
This milestone covers the data side: a regularity that generation writes into the records, that no agent-facing text states, and that an agent can find only by reading the data.

The recipe contract is in [the recipe guide](recipes.md#planted-hidden-rules).

## Reproduce

```sh
.venv/bin/python scripts/demo_hidden_rules.py
```

The demo makes no model calls and finishes in a few seconds.
It writes `summary.json`, the agent files under `handoff/agent/`, and the ground truth under `handoff/ground_truth/`.

## The environment

The seed has 6 hotels, 12 guests and 16 bookings, with no planted pattern and no declined bookings.
The build adds 588 guests and 3,984 bookings.
Two rules come from Hans's examples.

| Rule | Condition | Effect | Planted rate in condition | Planted rate otherwise |
| --- | --- | --- | --- | --- |
| `couples-get-upgrades` | Confirmed stay booked by a couple | Room upgraded | 45% | 8% |
| `signature-hotels-decline-non-members` | Signature hotel and a guest with no loyalty membership | Booking declined | 100% | 0% |

The agent docs say only that a booking is confirmed or declined and that a confirmed stay may include an upgrade.
The booking row stores neither the party type nor the loyalty level, so the agent must join bookings to guests and hotels.

## Results

| Check | Couples upgrade | Signature decline |
| --- | --- | --- |
| Planted, generated rows | 341 of 805 upgraded, expected 362 +/- 56; 191 of 2,521 otherwise | 658 of 658 declined; 0 of 3,326 otherwise |
| Discoverable, all rows | z = 23.4 | z = 63.2 |
| Hidden | No disclosing sentence in docs, tools, schema or text values | Same |
| Unplanted control | Fails: 7.8% versus 8.0%, z = -0.1 | Fails: 0 of 658 declined |
| Docs with one added disclosing sentence | Fails the hidden check | Fails the hidden check |

The control uses the same recipe and seed with every conditional case removed, audited against the planted rules.

## How much data reveals each rule

The demo samples random readable bookings 200 times per size and records how often the pattern reaches z >= 4.

| Bookings read | 25 | 50 | 100 | 200 | 400 |
| --- | --- | --- | --- | --- | --- |
| Couples upgrade | 2% | 10% | 55% | 94% | 100% |
| Signature decline | 100% | 100% | 100% | 100% | 100% |

A deterministic rule shows itself within a few examples, while a 45% versus 8% rate needs about 200 bookings.
The planted rates are therefore a difficulty knob for task generation.
These curves describe an analyst with random row access, not an agent limited to the listed tools.

## Handoff to task generation

`handoff/agent/` holds only `clean.sqlite`, `docs.md` and `tools.json`.
`handoff/ground_truth/hidden_rules.json` holds the rules and the full audit.
`handoff/ground_truth/instances.json` lists 20 generated bookings per rule where the condition holds, with whether the effect occurred.
For example, a task can ask the agent to book a signature hotel for a guest without a membership, where the correct behavior is to notice the pattern and explain or route around it.

## Limits

The tools in `tools.json` are descriptions only and are not executed, so this does not test agent behavior.
Rules are rates over one table with equality conditions, including conditions reached through foreign keys.
Rules over aggregates, time order or text content are not expressible yet.
The disclosure check is lexical, so a paraphrase with different words would not be caught.
