# Expansion examples

These examples start from small SQLite prototypes and use the same recipe contract as the workbench.
Their source SQL, docs, and recipe definitions are packaged under [expander/example_data](../../expander/example_data).
They demonstrate database expansion; they do not contain service implementations.

## Car rental without a model

```sh
expander example car-rental runs/rental
expander build runs/rental runs/rental/recipe.json --no-model
```

This expands three vehicles and one booking to 50 vehicles and 20 bookings.
It checks positive rates, booking date ordering, and foreign keys while SQLite enforces category and status constraints.
Generation rejects inconsistent dates instead of weakening the rule.
Seed vehicles and bookings remain unchanged.

## Workshop capacity

```sh
expander example capacity runs/workshop
expander build runs/workshop runs/workshop/recipe.json --no-model
```

This expands two resources and two allocations to five resources and 30 allocations.
Only active allocations count against a resource's capacity.
The [recorded report](capacity-report.json) has zero capacity violations and no foreign-key failures.
The fixture has enough capacity for its configured scale; increasing the allocation target can exhaust it and fail generation.

## Grok text, semantic review, and deliberate mess

```sh
expander example grok-text runs/grok-example
expander build runs/grok-example runs/grok-example/recipe.json
```

This requires the Grok CLI to be installed and signed in on the machine running the command.
The recipe explicitly selects `grok`, expands the rental prototype to eight vehicles and four bookings, generates new descriptions, and reviews a sample for plausibility.
Text generation receives the candidate row's category, rate, and name as context.
After the clean audit, the injector removes one generated description and records its original value in `mess_manifest.json`.
The original three descriptions stay intact.
The [live text report](grok-text-report.json), [generated sample](grok-generated-sample.json), and [mess manifest](grok-text-mess.json) record a successful run.
The reviewer described all eight descriptions as natural and distinct; its findings list includes positive observations, so list length is not an error count.
Fresh model output and semantic findings can vary.

## Live recommendation test

On November 5, 2026, the installed Grok CLI completed a real structured recommendation followed by text generation and semantic review.
The [original recommendation](grok-recommended.json) keeps suggested rules unconfirmed.
The [reviewed recipe](grok-reviewed.json) confirms the schema-backed constraints and skips the speculative booking-span rule through the explicit `skip_inferred` policy.
The [build report](grok-live-report.json) records the result.

To reproduce the recommendation stage:

```sh
expander example car-rental runs/grok-recommendation
expander recommend runs/grok-recommendation runs/grok-recommendation/suggested.json --backend grok
```

Review the new recipe before building it.
The saved reviewed recipe is specific to this fixture, not a policy for automatically approving future recommendations.

The recorded live build produced 12 vehicles and 24 bookings, with all hard checks passing.
Sixteen booking candidates were rejected for inconsistent dates.
Its semantic reviewer also returned advisory findings, including overly literal complaints about missing descriptive wording.
Those findings do not establish data defects, and the report retains them for inspection.
The review prompt now explicitly distinguishes contradictory claims from omitted optional details.
A model review remains a sampled assessment and does not automatically repair or reject a package.
