# Reusable data generation pipeline

The generator accepts SQLite schemas without domain-specific generation code.
It combines deterministic structure, coherent source sampling, joint model generation, and explicit acceptance tests.
Retail and airline are validation cases rather than hardcoded requirements of the generic engine.

## How a build works

1. Inspect the seed schema and validate the saved recipe, group membership, field dependencies, and requested table sizes.
2. Expand parent tables before their dependents, retaining every original record.
3. Allocate keys, references, categorical choices, numeric values, and coherent source tuples programmatically.
4. Assign stable scenario slots and ask the selected model to generate related fields jointly with fixed values, referenced parent records, examples, and observed repetition as context.
5. Calculate derived numeric fields, validate required formats, and reject candidates that violate database constraints, reviewed rules, uniqueness, or configured diversity targets.
6. Retry rejected slots within bounded budgets, audit the complete database, and publish the package only after all hard checks pass.

The gateway is explicitly configured at `https://gateway.huanzhimao.com:8443/v1`.
No provider fallback, local model inference, or compute provisioning is involved.

## Start with an unfamiliar schema

```sh
expander import input.sqlite runs/my-source --docs domain.md --tools tools.json
expander recommend runs/my-source runs/my-recipe.json \
  --backend gateway --add-rows 1000 \
  --guidance 'Generate varied workloads and coherent histories. Preserve documented relationships. Use meaningful scenario axes and explicit diversity targets.' \
  --base-url https://gateway.huanzhimao.com:8443/v1 \
  --key-file /path/to/private/gateway-key
```

The recommendation preserves requested counts and cannot self-confirm new rules.
It retries malformed or infeasible proposals up to three times, including diagnostic feedback.
Rejected recommendations are retained beside the source.
Review the proposed recipe, including any new rules, before building.
A model proposal can still miss a domain relationship; the observation validation case required a reviewed calendar-capacity constraint and a larger joint field group.

```sh
expander build runs/my-source runs/my-recipe.json \
  --output runs/my-builds --cache runs/my-cache \
  --base-url https://gateway.huanzhimao.com:8443/v1 \
  --model deepseek-flash --key-file /path/to/private/gateway-key
```

The key is read from the file into the process environment and is excluded from recipes, cache keys, and call logs.
The CLI also supports the existing gateway environment variables.
Choose a batch size appropriate to schema width and provider output limits.
The live validation recipes use eight rows per model batch.

## Coherent field groups

An entity can declare `generation_groups`.
Every `kind=model` field must belong to exactly one model group.
Programmatic keys, references, and derived fields stay outside those groups.

```json
{
  "mode": "model",
  "fields": ["start_date", "end_date", "frames", "exposure_seconds"],
  "guidance": "Generate coherent dates and exposure settings. Runtime must fit the inclusive calendar interval.",
  "axes": {
    "workload": ["light survey", "medium survey", "large survey"],
    "calendar": ["single night when possible", "multi-night campaign", "week-long campaign"]
  }
}
```

The output schema is built from the actual SQLite columns, including aliases for unusual SQL identifiers.
Numeric and text values are checked without coercing numeric strings into typed model fields.
Every response must return each candidate index exactly once and cannot add columns or replace fixed keys.
Multiple model groups execute in recipe order, so later groups see earlier generated fields.
Standalone text generation also receives fixed row values and referenced parent records.

Scenario axes use independently shuffled cycles with a stable slot number and seed.
Complete cycles balance each axis independently, and retries retain their original scenario slot.
This controls requested coverage, not proof that the model followed the scenario's meaning.
Use actual field-level acceptance targets and domain constraints to verify the resulting records.

## Preserve known combinations

A sample group copies all member fields from the same seed row.
Its fields use `kind=sample`.

```json
{
  "mode": "sample",
  "sampling": "coverage",
  "fields": ["city", "state", "zip"]
}
```

This preserves observed geographic combinations instead of independently mixing incompatible values.
`frequency` samples shuffled seed-row cycles and retains empirical frequencies before rejection.
`coverage` samples distinct observed tuples in shuffled cycles.
Neither mode invents new tuples or resamples growing output.
Choose joint model generation when new combinations are required, with suitable validators.

Scalar sample generators offer the same frequency and coverage options.
A choice generator supports either positive relative `weights` or balanced `sampling=coverage`.
Weighted probabilities and balanced coverage cannot be combined.

## Relationships, arithmetic, and formats

A reference generator defaults to all available parent records.
Set `reference_scope=generated` to link new child rows only to newly generated parents.
That mode samples new parent keys in shuffled cycles, providing broad parent coverage.
Parent records are included in model context for dependent fields.
It fails clearly when no eligible new parent exists.

For a declared composite foreign key, the starter creates matching reference generators across its columns.
The engine samples one complete parent tuple and retrieves parent context using the entire key.
Use the same reference scope on every component.
Tables with opaque BLOB columns can be preserved at their original size while other tables expand.
Inspection hides binary values from previews and model context.
The build limit applies to additions per table, currently 100,000, so a large seed can be used for a smaller expansion.

Use `kind=derived` with `operation=sum`, `product`, or `difference` and an `inputs` list for deterministic arithmetic.
Inputs reference other numeric fields in the same row.
The generator orders derived dependencies, rejects cycles and invalid numeric inputs, and uses decimal arithmetic rounded to the configured precision for noninteger outputs.
`precision` accepts 0-12 decimal places and defaults to 2 for compatibility; choose it to match the units rather than applying currency rounding to every domain.
Integer outputs must be integral.
This is a fixed operation vocabulary, not model-written Python or SQL.

Set `value_format=email`, `date`, `datetime`, or `json` where needed.
Dates must use canonical `YYYY-MM-DD`; datetimes require an ISO timestamp with a T separator.
JSON format rejects nonfinite constants.
Format checks validate syntax, not real-world existence or factual correctness.
Text uniqueness uses Unicode normalization, case folding, and collapsed whitespace without rewriting accepted text.

## Generate and audit parent-child bundles

[Reviewed relationships](recipes.md#reviewed-parent-child-relationships) let callers make table budgets, eligible targets, and aggregate rules explicit in the recipe.
The planner allocates each child budget across new parents before generating rows.
The engine proposes a parent and its children, derives parent totals, and checks the persisted bundle in one SQLite savepoint.
Failed attempts roll back the bundle and its accepted-cohort statistics before retrying the same allocation.
A final joined audit checks counts, totals, ownership, and changes to seed groups before the build is packaged.

The generic engine has been exercised with Chinook invoices, narrow tau² telecom and banking projections, and a separate repair-shop schema with composite keys.
Run `python scripts/verify_sqlite_bundles.py AUDIT_FIXTURES NEW_OUTPUT_DIRECTORY` with the three audited SQLite files to reproduce the domain builds and corruption checks.
The repair-shop regression also tests weighted counts, filtered catalogs, two sibling child tables, rounding, infeasibility, and rollback.

Bundles can nest, so a customer bundle can hold lines, devices, bills, and each bill's line items.
The full tau² telecom document maps to SQLite and back without loss, and its expansion is reloaded and operated by the pinned native backend.
Reviewed [behavioral coverage](recipes.md#behavioral-coverage) then gates the build on expected versus observed category counts.
See [the November 19 acceptance results](acceptance-2026-11-19.md).

## Enforce diversity on accepted data

Each entity can declare targets on single fields or combinations.
Thresholds apply only to newly accepted rows.

```json
{
  "fields": ["frames", "exposure_seconds"],
  "min_distinct": 24,
  "min_novel_fraction": 0.8,
  "max_share": 0.1,
  "unique": false
}
```

`min_distinct` counts distinct generated combinations.
`min_novel_fraction` measures combinations absent from the seed.
`max_share` limits the fraction belonging to one combination.
`unique` forbids duplicate generated combinations.
Rejections do not advance these counters or satisfy coverage.

Incremental checks reserve enough remaining slots for the final targets, while the final report verifies all targets again.
Obvious impossibilities fail before generation, including novelty targets on source-only tuples and distinct counts exceeding available rows or sampled support.
Do not use generated IDs as evidence of substantive diversity.
Closed categories and references generally need coverage rather than novelty.
These targets assess value distributions, not semantic equivalence or task difficulty.

## Recovery and provenance

`--cache` explicitly enables content-addressed replay of schema-validated model responses.
Cache keys include the complete prompt, output schema, backend, and selected gateway settings.
Cached payloads are hashed, checked for integrity, and validated again before use.
The entire build still starts from the immutable seed and reruns all acceptance tests.
This recovers earlier model work after a failed build without treating cached responses as automatically accepted records.
Cache replay records zero new model calls and no new token usage.
Fresh builds without a cache may receive different model output despite an identical seed.

Reports contain per-field diversity measurements, diversity-gate results, rejection counts, generator version, and generator source hashes.
Recipes, model-call receipts, seed hashes, and artifact hashes remain part of the output package.
A failed build publishes no database package; keep the cache if recovery is needed.
Call usage covers recorded returned responses and should not be treated as a complete provider billing statement after interrupted or malformed calls.

## Validation and scope

The automated tests exercise generic schema handling, tuple coherence, derived arithmetic, original-row preservation, novelty, concentration limits, and rejection behavior without calling a model.
For a fresh optional gateway validation using relational projections of the pinned tau² source:

```sh
runs/tau2-venv/bin/python scripts/validate_generation.py \
  --checkout runs/tau2-upstream --output runs/generation-validation \
  --records 32
```

This makes model calls using your configured gateway credentials.
The projections exercise the generic SQL generator; they are not complete benchmark databases.
Use the full-schema expansion and snapshot publisher before executing upstream benchmark tools.

Hard validation does not establish every unmodeled domain invariant.
Unchanged tables with cyclic foreign keys can be carried through a build.
Expanding tables whose dependencies still form a cycle requires a specialized strategy.
Nested JSON semantics need checks beyond valid JSON syntax, unless the document has a reviewed lossless SQLite mapping such as the telecom one.
Generated environment data does not automatically supply new tasks, disjoint training/evaluation cohorts, or verified learner trajectories.

### Use application evidence when available

The ToolSpace paper uses observed tool calls to find data and state dependencies and validates synthesized state through execution.
Its strategy of keeping recorded state where it suffices also applies to expansion: preserve reference catalogs and opaque artifacts, then generate state where the intended use needs more coverage.
For a standalone database, use declared keys and reviewed rules as the evidence.
When application schemas, policies, or local execution traces are available, use them to propose additional checks and validate on a disposable snapshot.
An observed pattern can suggest a rule. It takes independent evidence to establish that the rule applies outside the observed cases.
The paper studies tool-use outcomes and reports generated file counts as a cost proxy.
Measure actual generation time, token usage, validity, and scenario coverage on our own datasets.
[ToolSpace, sections 4.1 and 6.4](https://arxiv.org/pdf/2611.05036)
