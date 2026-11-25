# November 19 acceptance milestones

This milestone adds three tested capabilities on top of the [November 18 release](release-2026-11-18.md).
The November 18 files, hashes and measurements are unchanged and remain the historical release.
New artifacts carry the `20261119` or `r2` name, so they cannot be confused with the pinned release.
The public evidence is https://test.matusha.xyz/#acceptance.

| Milestone | Receipt | Result |
| --- | --- | --- |
| Behavioral coverage for retail | `runs/retail-r2-20261118/acceptance.json` | Pinned release fails 8 of 13 behaviors; corrected candidate passes all 13 on 5 seeds |
| Native telecom round trip | `runs/telecom-native-20261119/acceptance.json` | Lossless seed round trip; 3 expanded builds pass audits, 13 independent checks and the native worker |
| Held-out rule discovery | `runs/discovery-20261119/score-1-raw-proposals.json` and `validation.json` | 0 of 6 runs produced a valid recipe; 76 of 100 rule slots hit across 10 captured proposals |

## 1. Behavioral coverage as a release acceptance check

Run `runs/tau2-venv/bin/python scripts/retail_behavior_release.py` to reproduce the receipt.
The reviewed behaviors live in `recipes/retail-release.json`.

### The old failure

The pinned November 18 retail release shipped every one of its 15,000 generated orders to the customer's profile address.
The seed ships 200 of 1,000 orders elsewhere: 172 to another state, 18 to another city in the same state, and 10 to another street in the same city.
The pinned release also had no gift card payments, gave every cancelled order a cancellation reason the seed never records, and removed fulfillments from cancelled orders.
The pinned release fails 8 of the 13 reviewed behaviors.
An independent SQL projection reproduces the same seed and generated counts for every frequency behavior.
The pinned files are hashed before and after the run and did not change.

### What changed in generation

The corrected generator copies whole seed customer histories as templates.
Each generated customer copies one seed customer's payment-method structure and, per order, its status, basket size, payment source, transaction pattern, fulfillment presence and shipping-address shape.
Names, emails, addresses, baskets and identifiers are new.
Only the pristine upstream seed supplies templates, so generated records never become templates.
Templates are drawn in shuffled full cycles, so 7,500 customers reproduce seed frequencies exactly.
Split shipments are a reviewed departure at a 20% rate among eligible multi-item orders.

### The three policies

- Seed-frequency targets keep each category within four binomial standard deviations of its seed share and forbid categories that never occur in the seed.
  Ten behaviors use this policy, including alternate shipping by address shape, payment source by order status, refund histories and items per order by status.
- Rare valid case minimums require at least 15 generated examples of cases that the seed has only 1 to 22 times.
  For example, a processed order shipped to another city in the same state occurs twice in the seed.
- Deliberate departures state the reviewed shares and a written rationale.
  Split shipments are the only retail departure.

### Results

All five seeds, 20261118 through 20261122, pass all 13 behaviors.
Each seed adds 7,500 customers and 15,000 orders in about 3.7 seconds.
Every seed has 2,580 other-state, 270 same-state other-city and 150 same-city other-street orders against the same expected counts.
Python extraction and the independent SQL projection agree on all 9 cross-checked behaviors for every seed.
A seed-sized negative control of 500 customers matches seed shares but fails both rare-case minimums.
Four corrupted copies each fail the behaviors they target, for example rerouting every order to the profile address fails three behaviors.
The native tau2 backend read all 15,000 generated orders and 7,500 generated customers.
A gift card cancellation refunded the card, an alternate-address order was readdressed and a delivered alternate-address order accepted a return.
A fresh load restored the changed orders.
All 16 exported Python tool bindings matched native observations: 11 successful calls and 5 expected rejections.

## 2. Native telecom round trip

Run `runs/tau2-venv/bin/python scripts/telecom_native_release.py` to reproduce the receipt.
The reviewed recipe is `recipes/telecom-native.json`.
The worker harness contract is in the docstring of `scripts/telecom_native_worker.py`.

### Lossless mapping

`expander/telecom_native.py` maps the full native tau² telecom document to seven SQLite tables and back.
Nested lists keep their order through position columns.
Native to SQLite to native returns the identical document, and SQLite to native to SQLite returns identical rows.
A document that SQLite cannot represent, such as one line listed by two customers, is rejected before any file is written.

### Expansion through the generic path

The seed is imported with the ordinary `import` path and expanded with the generic SQLite engine.
Telecom needed four generic engine features, now documented in [the recipe guide](recipes.md#nested-bundles-lookups-and-formatted-text).

- Nested bundles let a customer own lines, devices, payment methods and bills, while each bill owns its line items.
- A bundle-scope reference lets a bill charge only lines owned by the same customer.
- A per-reference child count gives each bill exactly one plan charge per customer line.
- Lookups and format templates price each charge from its line's plan and name it like the seed, for example `Premium Plan - Line 555-893-5234`.

Whole-history templates sample a seed customer with the same number of bills, so bill status sequences keep seed shares.
The first build was refused by coverage because Disputed bills at the first position appeared 32 times against 83 expected.
The fix changed generation, and the tolerance was not changed.

### Results

Three seeds, 20261119 through 20261121, each add 250 customers, 750 lines, 750 devices, 500 bills and 330 payment methods.
The bill items follow the generated lines, giving 1,444 to 1,508 per seed.
Each build took about 1.3 seconds with no rejected bundles.
Each build passes the product audit, all eight joined checks and all nine coverage behaviors.
The expanded SQLite exports to a native document and back without loss.
Thirteen independent SQL invariants report zero violations, including bill totals, one plan charge per line per bill, unambiguous phone lookup and untouched seed rows.
The pinned native backend accepts the expanded document losslessly and every seed record is unchanged.
It ran 4,750 native read calls across every generated customer, line, device and bill.
Eleven native state-changing operations on generated records each changed exactly the expected records, including four expected rejections.
For example, `refuel_data` on line L-G36 raised Draft bill B-G31 from 85.00 to 85.20 at the plan's refuel price.
The mutated native state maps back to SQLite without loss, and a fresh load restores the pristine hash.
Seven of eight corrupted copies fail the product audit, and seven fail an independent SQL invariant.
Making every generated line Active fails only the coverage check, and a contact phone that collides with another customer's line fails only the independent check.
Every corruption is caught by at least one of them.

### The prior projection

The November 18 telecom SQLite projection is preserved as historical.
It was never loaded by the native backend.
Its minimal schema dropped native fields and its `expanded-` identifiers broke native prefix routing.

## 3. Held-out rule discovery

The experiment files are in `experiments/discovery-20261119/` and the receipts are in `runs/discovery-20261119/`.
See [the experiment README](../experiments/discovery-20261119/README.md) for the protocol.

The fixture is an unfamiliar community-garden allotment schema with five tables.
The model received only what `expander recommend` sends: the schema, five sample rows per table, the handbook and the starter recipe.
The 16 expected rules were written separately, hashed before any model call, and kept out of every model input.
Each raw proposal was frozen before review, and the reviewed recipe was frozen before scoring.

### Raw model proposals

DeepSeek Flash ran through the configured gateway with the product's ordinary recommendation step.
Six runs made 18 attempts and produced no valid recipe, because every attempt failed schema validation.
Ten rejected outputs were captured with usage after a logging fix, and eight earlier attempts were lost.
The first captured attempt from each of three runs hit 23 of 30 expressible rule slots, with a 95% Wilson interval of 59% to 88%.
All ten captured proposals hit 76 of 100, with an interval of 67% to 83%.
The capacity rule was malformed in 8 of 10 proposals, and the fee set rule was omitted in 9 of 10.
Six proposed rules were false, for example encoding "at most twelve harvest logs per assignment" as a sum of log identifiers.
No proposal fell for any of the six seed traps, such as limiting membership to the two kinds present in the seed.
The captured calls used 192,284 tokens, 125,056 of them cached prompt tokens.
The gateway reported no dollar cost.

### Review and validation

A fresh-context reviewer without access to the key decided 19 rules, edited 4, rejected 5 and added 4 in two builds and about five minutes.
The reviewer was an AI subagent, not a human.
The reviewed recipe hit all 10 expressible rules with no false rules.
Five rules that the recipe language cannot express were kept as notes, and the harvest-within-assignment rule was missed.
The reviewed build satisfies all 16 key rules under independent SQL checks.
Each of the 11 critical rules was tested with a corrupted copy of generated records only.
The product caught all 7 expressible corruptions and none of the 4 inexpressible ones.
The independent checks caught all 11.

## Limitations

- No discovery run produced a valid recipe without review, and usage for eight attempts was lost before the logging fix.
- The discovery reviewer was an AI subagent, and the product does not enforce rules its recipe language cannot express.
- The telecom product audit misses a customer contact phone equal to another customer's line number, which only the independent check catches.
- New telecom bills carry only plan charges, and every new customer has at least one line; both are declared departures.
- The telecom seed has only 4 customers, so templates repeat heavily.
- Retail coverage matches seed shares exactly because templates cycle through every seed customer, so it does not add unseen history shapes beyond the declared departure.
