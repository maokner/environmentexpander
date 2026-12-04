# Expansion recipes

For joint model fields, coherent source groups, derived arithmetic, field formats, distribution targets, and cache replay, see [the reusable pipeline](generation-pipeline.md).

Recipes are versioned JSON documents validated by `expander/spec.py`.
They contain an entity entry for each imported table, a generator for each writable field, additional rules, and optional relationship and mess settings.
Generated columns are preserved and omitted from inserts.
The database schema, triggers, and original rows remain unchanged.

## Rule templates

| Template | Parameters | Meaning |
| --- | --- | --- |
| `range` | `field`, `min`, `max` | Inclusive numeric bounds; at least one bound is required; null and nonnumeric values fail. |
| `allowed_values` | `field`, `values` | Value must belong to the supplied nonempty list; null fails. |
| `relationship` | `field`, `target_table`, `target_field` | Every nonnull source value must exist in the target field. |
| `field_order` | `field`, `other`, `operator` | Compare two fields using `<`, `<=`, `>`, `>=`, or `==`; null fails. |
| `capacity` | `group_field`, `amount_field`, `target_table`, `target_field`, `capacity_field` | Sum allocations per resource and compare with capacity; missing resources and negative or nonnumeric quantities fail. |
| `plausibility` | `guidance` | Ask the selected model to review at most 30 sampled rows; record findings without automatically changing the data. |

Every rule has an `id`, `table`, `source`, `evidence`, and `confirmed` flag.
Model suggestions cannot self-confirm or claim schema provenance without extracted evidence.
The `block` policy requires review of every rule.
The explicit `skip_inferred` policy skips only unconfirmed inferred rules and lists their IDs in the report.

Capacity optionally accepts `status_field` and a nonempty `statuses` list together to filter allocations.
Capacity is a grouped total, not a temporal overlap check.
Field ordering uses SQLite comparisons; date strings should use a consistent ISO format.
SQL identifiers are quoted, values are bound parameters, and the model never supplies executable SQL.

Schema extraction adds single-column foreign-key rules, including references that omit the target primary-key column.
Starter recipes use new sequences for primary keys and single-column unique fields, preserve the numeric affinity of numeric sequences, and leave all-null optional fields empty.
Other constraints, including CHECK expressions and composite keys, remain enforced by SQLite even when they have no editable rule row.
For a declared composite foreign key, the starter assigns reference generators to its columns together where the key can be sampled as a unit.
Matching reference generators use one parent tuple and must agree on `reference_scope`.
For overlapping keys, the starter gives wider keys priority and SQLite still checks every declared constraint.

## Field generators

| Kind | Settings | Behavior |
| --- | --- | --- |
| `sequence` | `prefix`, `width` for text | Integer fields use the current maximum plus one. Text fields continue the largest `prefix` plus number already in the table, zero-padded to `width`, with no gaps. |
| `integer` | `min`, `max` | Seeded uniform inclusive integer bounds. |
| `number` | `min`, `max` | Seeded uniform values rounded to two decimal places. |
| `choice` | `values` | Seeded choice from a nonempty list. |
| `sample` | `jitter_days`, `noise`, `vary_digits` | Shuffle seed values, nulls included, and consume them without replacement, restarting after each complete cycle. With `jitter_days`, ISO dates and datetimes move by up to that many days, inside the seed's range, keeping their format. With `noise`, numbers move by a normal amount with that fraction of the seed's standard deviation, inside the seed's range, rounded to `precision`. With `vary_digits`, the last that many digits of the text are new, keeping its layout. |
| `reference` | `target_table`, `target_field` | Sample a nonnull value from a referenced table. |
| `date` | `start`, `days` | ISO date sampled from the inclusive range starting at `start`. |
| `text` | `guidance`, `unique` | Generate text through the selected model in batches of at most `batch_size`; optionally reject blank or repeated values. |
| `conditional` | `values`, `weights`, `inputs`, `cases` | Weighted choice whose weights depend on other values in the same row; see [hidden rules](#planted-hidden-rules). |
| `pattern` | `pattern` | `#` becomes a digit, `?` a lowercase letter, `!` an uppercase letter and `%` a lowercase letter or digit. |
| `lookup` | `via`, `target_field` | Copy a field from the row reached through declared foreign keys; see [lookups](#nested-bundles-lookups-and-formatted-text). |
| `person` | `role` | One realistic US person per row, shared by every person field; see [people](#people). |

### The starter recipe

The starter recipe is measured from the seed, so a first build looks like the seed without any setup.

- Text keys continue the seed's scheme.
  Keys made of one shared prefix and a number continue the numbering, and keys of one length get a character-class `pattern` when at least five seed keys show it.
- A column equal to a parent column through a declared foreign key in every seed row becomes a `lookup`, such as an invoice's billing address.
- Date columns become `sample` with `jitter_days` set to twice the seed's average gap between distinct dates, at most a year.
- Numeric columns with at least 20 distinct values, mostly unique, become `sample` with `noise` from Silverman's rule of thumb and the seed's decimal places.
- Text columns with at least 20 distinct values, mostly unique, where most values contain a space and the average is at least 12 characters, become model `text` in the seed's style.
  Such a build needs a model backend.
- Tables with an email, or a first and a last name, get `person` fields by column name.
  Address fields get US addresses only when at least 90% of the seed's countries or states are in the US.
  Elsewhere, the address fields and the phone form one sample group, so city, region and postal code agree, with a new house number and phone line number.

Dates that keep an order in every seed row, within the row or against the parent row, keep it in generated rows; candidates that break the order are rejected and retried.

### People

`person` fields draw from `recipes/retail-identity-vocabulary.json` and `recipes/retail-geography-vocabulary.json`, which were drafted by the model and reviewed.
Full names are unique and differ from every existing name, and emails are unique, at real providers, in common formats.
Addresses are unique and use real cities, ZIP codes and area codes.
Formats follow the seed: phone layout, state codes or names, ZIP+4 and the country spelling.
Roles are `first_name`, `last_name`, `full_name`, `email`, `phone`, `address1`, `address2`, `street_address`, `city`, `state`, `zip`, `country` and `birth_date`.

The starter recipe does not infer numeric bounds or enums from a few observations.
Sampling reads only the original seed, so early generated values cannot become disproportionately common through repeated resampling.
Each full cycle preserves seed frequencies before constraint rejection; constraints can still change the accepted distribution.
Sampling does not create novel text and can conflict with uniqueness constraints; choose `sequence` or `text` where appropriate.
Structured fields are generated programmatically, and hard constraints reject inconsistent candidates.
Text batches receive each candidate row in order, including its structured values and any text fields already generated.
Set `unique=true` on text generators that need new distinct values, such as email addresses or identifiers expressed in natural language.
The workbench exposes this as **Require new, unique text values** under Customize fields.
Uniqueness checks include seed values, earlier batches, and earlier accepted rows in the same batch, using Unicode normalization, case folding, and collapsed whitespace.
Accepted text is never rewritten.
Duplicates and blanks are rejected within the existing bounded attempt budget, and subsequent prompts receive previous values and the last rejection.
The default is false because labels and ordinary descriptions may legitimately repeat.
New recommendations are instructed to enable uniqueness where appropriate; saved recipes retain their explicit settings.

This lets text agree with category and numeric values; dependencies between separately generated structured fields still need specialized generators.
Highly correlated data may exhaust the bounded retry budget and require more specific generators.
Table dependencies are ordered using foreign keys and reference generators; cycles currently fail with an actionable error.

`seed` controls programmatic randomness.
Fresh model calls can vary; current model logs preserve requests and responses but are not a replay cache.

## Reviewed parent-child relationships

Add `owned_children` and `eligible_references` to a starter recipe JSON, then set the affected field generators to `{"kind": "bound"}`.
Each binding has an `id`, `source`, `evidence`, and `confirmed`.
Set `confirmed: true` after checking the relationship, its exceptions, and the count policy against the seed and any application documentation.
A binding with `source: "schema"` must match a declared foreign key.
For relationships such as payment ownership that the application enforces outside SQLite, use reviewed `documented`, `manual`, or `inferred` evidence.
The starter continues to work with ordinary row generators.

An `owned_children` entry groups each new parent with its children.
For example, set `InvoiceLine.InvoiceId` and `Invoice.Total` to `kind: "bound"` and add this entry.

```json
{
  "id": "invoice-lines",
  "parent": "Invoice",
  "child": "InvoiceLine",
  "fields": {"InvoiceId": "InvoiceId"},
  "source": "schema",
  "evidence": "Declared InvoiceLine foreign key",
  "confirmed": true,
  "count": {
    "minimum": 1,
    "maximum": 14,
    "evidence": "Observed line counts per seed invoice"
  },
  "totals": [
    {"field": "Total", "factors": ["UnitPrice", "Quantity"], "precision": 2, "rounding": "half_up"}
  ],
  "coverage": [
    {"parent_fields": ["BillingCountry"], "child_fields": ["UnitPrice"]}
  ]
}
```

`fields` maps child fields to a unique, non-null parent key, including composite keys.
Use `copied_fields` to copy additional parent attributes into child fields, for example the parent's region into a child region used to filter its catalog references.
A parent may own several child tables.
Each child table has one owner.
A child table may itself own children, so a customer can own lines and bills while each bill owns its line items.
The whole tree is generated, checked, and rolled back as one bundle.
Set `position_field` to number children 0, 1, and so on within each new parent, for example a list position in a nested native document.

The count policy applies to additions, and each table's `target_count` remains the final row count.
Omit `weights` to sample observed counts, including zero where present and within bounds, or specify positive weights keyed by preferred child count.
The planner uses these preferences and adjusts allocations within the hard minimum and maximum to meet the exact child budget.
When the budget forces a boundary, all parents receive that boundary count.
When the seed has no usable observations and bounds leave a choice, supply explicit weights.
Keep assumptions for small seeds in the count policy's evidence.

Each total sums the product of its named numeric factors per child and rounds the sum once.
An empty group totals zero.
Choose `half_up` for ties away from zero, `half_even` for ties to the even digit, or `down` for rounding toward zero.
Totals are checked again against values persisted by SQLite.

An `eligible_references` entry samples all its output fields from the same target row.
For example, a banking recipe can use this binding with `kind: "bound"` on `payment.account_id` and `payment.owner_id`.

```json
{
  "id": "payment-account-owner",
  "table": "payment",
  "target_table": "account",
  "fields": {"account_id": "id", "owner_id": "owner_id"},
  "scope": "generated",
  "source": "documented",
  "evidence": "A payment belongs to the owner of the referenced account",
  "confirmed": true
}
```

`fields` must include a declared unique key on the target.
An optional `match` maps already generated source fields to target fields that must be equal before sampling.
For example, `"match": {"market": "market"}` selects only catalog rows for the candidate's market.
Set `scope` to `all`, `seed`, or `generated` to control which target rows are eligible.
A candidate with an empty eligible pool can retry within the configured attempt limit.
The failure identifies the binding and filter.

```sh
expander import source.sqlite environment
expander build environment reviewed-recipe.json --no-model --output builds
expander audit environment reviewed-recipe.json builds/<id>/clean.sqlite
```

`audit` checks the saved database against the recipe and seed and exits nonzero on a failed check.
It also profiles draft relationships and lists those awaiting confirmation.
Run it with the starter-sized targets for seed review.
The build report's `joined_audit` shows seed exceptions, affected seed parents, child-count histograms, and the requested joined slices for seed and generated records.
`bundles` shows attempts and rejection reasons.
Untouched inherited exceptions in reviewed relationships are recorded, while a change to an owned seed group fails acceptance.
Original SQLite checks and confirmed row rules still apply.

## Nested bundles, lookups, and formatted text

An eligible reference with `"scope": "bundle"` draws only rows generated earlier in the same root bundle.
For example, a bill line item may only charge a line owned by the bill's customer.
The validator requires the target table to be generated earlier in the same ownership tree.
Set `"exclusive": true` on a generated-scope reference when each target row may be used at most once, such as one device per line.

A count policy with `"each": "<reference id>"` creates exactly one child for each row that the named bundle-scope reference can draw, and uses each row once.
That child's `target_count` must be `null`, because the planner resolves it from the generated parents.
The resolved counts appear in the report as `resolved_target_counts`.

The `pattern` generator replaces each `#` with a random digit, for example `"555-8##-####"`, and also takes the `?`, `!` and `%` classes.
The `lookup` generator follows declared foreign keys named in `via` and reads `target_field` from the last row reached.
For example, `{"kind": "lookup", "via": ["line_id", "plan_id"], "target_field": "price_per_month"}` prices a charge from the line's plan.
Each hop must be one declared foreign key.

The derived `format` operation renders a `template` such as `"{plan_name} - Line {phone}"`.
Its placeholders must be exactly its `inputs`, optionally with the `lower`, `upper`, `slug`, or `last_segment` filter.
`last_segment` keeps the text after the last `_` or `-`, such as the tier in `cc_7a1b_gold`.
Templates cannot contain any other braces, attributes, or expressions.
An entity's `context` holds values computed for each candidate and available to derived fields, but never stored.
A context of kind `bound` can be an owned relationship's `position_field`, so a child's position feeds conditional or derived values without a stored column, such as the month of the sixth monthly statement.

An owned parent may use derived or conditional keys, such as `cc_{owner_id}_{tier}`, when their inputs are sampled, bound or context values rather than lookups, child totals or model output.
The parent derives them before its children are proposed.

An eligible reference may `match` on a lookup, derived or conditional value, including context, when it can be computed from fields available before the reference is drawn.
For example, a booking picks a `preferred_tier` from the guest's loyalty, then a hotel of that tier.
Audits check only matches on stored columns.

### Baskets

Line items of one order form a basket.
Set `basket_by` on an eligible reference to the child fields that identify the basket, such as `["InvoiceId"]`, and then:

- `distinct_in_basket` picks each target at most once per basket.
- `affinity` is a list of target fields with shares, tried in order: with its share, the next pick has the previous pick's value of that field, such as another track from the same album, else the same genre.
- `popularity` is a Zipf exponent over targets ranked by how often the seed references them, ties in a fixed random order, so a few targets sell more.
- `sort_in_basket` lists a basket's targets in key order, as receipts do; it cannot be combined with `match`.

A sample generation group with `match` samples only seed rows whose field equals the candidate's bound field, such as the seed bill at the same list position.
Add `match_siblings` with the owner key fields to also require that the seed owner had as many children as the new parent will have.
This copies whole histories, so a customer with three bills gets the status sequence of a seed customer with three bills.
Set `jitter_days` on a sample group to move every date in the copied row by one shared offset, so the row keeps its internal order without repeating the seed's dates.

The audit recomputes every lookup and derived field from the persisted rows and reports stale values under `joined.derived_fields`.
Bundle-scope references are also checked against each row's root bundle.

## Behavioral coverage

Integrity checks show that each generated record is valid.
They cannot show that an ordinary seed behavior survived expansion.
Add reviewed behaviors to the recipe's `coverage` list to make that an acceptance check.

Each behavior names a feature, a policy, evidence, and `confirmed`.
A feature is one of the following known extractors.

- `fields` counts combinations of columns in one table.
- `child_count` counts children per parent for a named owned relationship, with an optional `maximum_bucket`.
- `matches` tests whether row fields equal the fields of the row they reference.

The policy says what is expected.

- `seed_frequency` keeps each category's seed share within `max(absolute * n, z * sqrt(n * p * (1 - p)))`, with `z` 4 by default.
  A category that never occurs in the seed must not appear in generated records.
- `minimum` requires a rare but valid category at least a stated number of times.
- `departure` declares generated shares that deliberately differ from the seed and requires a written `rationale`.

The build fails with `Reviewed coverage failed` and writes no package when a behavior fails.
`audit` reports the same expected and observed counts per category under `coverage`.
Coverage features never contain code or SQL.

## Planted hidden rules

A hidden rule is a reviewed regularity that generation writes into the data and that no agent-facing text states.
It lets a task require the agent to discover an unwritten practice from the records it can read.
For example, front desks upgrade couples more often, or signature hotels decline guests without a loyalty membership.
Run `expander example hotel-hidden-rules <dir>` for a complete recipe with both rules.

### Planting with conditional generators

A `conditional` generator is a weighted choice whose weights depend on other values in the same row.
`inputs` names one to five writable, context or lookup fields of the row.
Each entry in `cases` has a `when` map from inputs to values and its own `weights`.
The first case whose values all match is used; otherwise the default `weights` apply.
Weights are nonnegative with a positive total, so a zero weight makes a value impossible in that case.
Conditional values are computed after lookups, in dependency order with derived fields, and can feed other conditional or derived fields.

```json
"room_upgraded": {
  "kind": "conditional", "values": [0, 1], "weights": [92, 8],
  "inputs": ["status", "guest_party"],
  "cases": [
    {"when": {"status": "declined"}, "weights": [1, 0]},
    {"when": {"guest_party": "couple"}, "weights": [55, 45]}
  ]
}
```

Here `guest_party` is a context lookup through `guest_id`, so the stored booking row shows no party type.

### Declaring the rule

Each entry in the recipe's `hidden_rules` list states what was planted, independently of the generators.

- `table` is the measured table, and `effect` names a field and the value whose rate the rule changes.
- `when` lists clauses that define the condition; every clause must hold.
- `among` optionally limits the measured population, for example to confirmed bookings.
- A clause has a `field`, an `equals` value and optional `via` foreign-key hops, as lookups use.
- `share_when` and `share_otherwise` are the planted effect rates in and outside the condition.
- `disclosure` lists phrases whose words, together in one sentence of agent-facing text, would reveal the rule.
- `statement`, `rationale` and `confirmed` record the reviewed intent.

Recommendations never propose hidden rules, and they leave proposed coverage behaviors unconfirmed.
Mess targets cannot include a field that a hidden rule measures.

### Acceptance

The build measures every hidden rule from the stored SQLite rows and fails with `Reviewed hidden rules failed` unless all three checks pass.

- Planted: generated rows match both planted shares within the coverage tolerance, `max(absolute * n, z * sqrt(n * p * (1 - p)))`.
  A share of 0 or 1 allows no deviation.
- Discoverable: across seed and generated rows, the effect rate differs between the condition and its complement in the planted direction.
  The two-proportion z score must reach `min_z`, 4 by default, with at least `min_support` rows, 30 by default, on each side.
- Hidden: no sentence of `docs.md`, of the strings in `tools.json`, of the schema SQL, or of any stored text value contains every word of a disclosure phrase.
  Words are compared in lowercase after removing one trailing plural `s`.

An unconfirmed rule fails the build.
`audit` reports the same measurements under `hidden_rules`, so an unplanted control build can be audited against the planted recipe.
A build with hidden rules writes `hidden_rules.json`, the private ground truth for task authors and checkers.
`report.json` lists the agent files and the private files.
Never give an agent `hidden_rules.json`, `recipe.json`, `report.json` or `manifest.json`.

## Generation and audits

The generator audits the seed against selected hard rules before adding data.
Each candidate row or parent-child bundle is inserted under a SQLite savepoint and rolled back if a database constraint or selected hard rule fails.
A final audit includes integrity and foreign-key checks.
The generator also compares original records and requested final counts, catching trigger side effects.

Each table's report includes per-field generated counts, distinct counts, distinct fractions, fractions absent from the seed, and largest-value shares.
Text comparisons use the same normalization as uniqueness checks.
These metrics describe accepted candidates and do not prove semantic variety or correct correlations.

Every build then runs the realism audit in `expander/realism.py`, reported as `realism`, and fails if any check fails.
For each grown table it checks the generated rows against the seed:

- Text keys match the seed's key scheme, and no generated key equals a key of another table unless the seed's keys already overlap.
- No text value starts with `expanded-` or is an email at a placeholder domain.
- At most half of the generated rows equal a seed row on their free fields, when there are at least four.
  Free fields exclude keys, foreign keys and fields whose values the recipe states, such as choices, lookups and derived values.
- Free fields whose seed values are mostly unique, with at least 20 distinct values, reuse seed values in at most half of the new rows.
- Nullable free fields keep the seed's share of nulls, within three standard errors plus two points.
- Copied parent fields measured in the seed hold in at least 99.9% of generated rows.
- Seed date orders hold in every generated row, and date fields have at least half the seed's variety, given the seed's date range.
- People have unique full names and emails that differ from the seed's.

Semantic findings are reported separately from `hard_pass`.
A successful package means its hard checks passed, not that semantic reviewers found no concerns.
Tool definitions and docs are copied, but tool code is not executed.

For deliberate mess, set `mess_rate` and explicitly list `mess_targets` as `table.field` strings.
Only nullable writable TEXT fields outside primary and foreign keys are eligible.
The injector selects `ceil(eligible_new_records * mess_rate)` distinct records and removes one eligible value per selected record.
It requires a single-column primary key and preserves seed records.
SQLite constraints remain active, so constrained targets can fail injection rather than weaken the schema.
All before/after values are recorded, and the resulting database is checked for changes outside that manifest.

## Model backends

`expander/model_cli.py` is the only process wrapper.
The recipe's `backend` is `grok` by default or explicitly `claude`.
The UI offers a backend dropdown, and `recommend --backend grok` selects the same path in the CLI.
Builds use the backend saved in their recipe.

Grok runs through `--prompt-file`, `--output-format json`, and `--json-schema`.
Built-in tools and web access are disabled, subagents are disabled, and permission mode is `dontAsk`.
The adapter reads Grok's `structuredOutput` envelope or its JSON `text` fallback.
Claude uses its own supported flags and `structured_output` envelope.
Claude tools, configured MCP servers, hooks, and slash commands are disabled.
Both CLIs run in temporary directories, preserve existing authentication, and validate responses with Pydantic before accepting them.
No provider is substituted automatically, and Codex is not implemented.

All model calls log the selected backend, reported model usage, tokens, cost, prompt, and validated result under gitignored `runs/`.
A timeout kills the process group, and failed or malformed responses are rejected.
Recommendation jobs and build jobs run in local background threads, with status available through the UI.
They do not survive a server restart.
