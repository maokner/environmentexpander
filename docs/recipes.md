# Expansion recipes

For joint model fields, coherent source groups, derived arithmetic, field formats, distribution targets, and cache replay, see [the reusable pipeline](generation-pipeline.md).

Recipes are versioned JSON documents validated by `expander/spec.py`.
They contain an entity entry for each imported table, a generator for each writable field, additional rules, and optional mess settings.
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

## Field generators

| Kind | Settings | Behavior |
| --- | --- | --- |
| `sequence` | `prefix` for text | Integer fields use the current maximum plus one; other fields use prefix plus attempt index. |
| `integer` | `min`, `max` | Seeded uniform inclusive integer bounds. |
| `number` | `min`, `max` | Seeded uniform values rounded to two decimal places. |
| `choice` | `values` | Seeded choice from a nonempty list. |
| `sample` | None | Shuffle nonnull seed values and consume them without replacement, restarting after each complete cycle. |
| `reference` | `target_table`, `target_field` | Sample a nonnull value from a referenced table. |
| `date` | `start`, `days` | ISO date sampled from the inclusive range starting at `start`. |
| `text` | `guidance`, `unique` | Generate text through the selected model in batches of at most `batch_size`; optionally reject blank or repeated values. |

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

## Generation and audits

The generator audits the seed against selected hard rules before adding data.
Each candidate is inserted under a SQLite savepoint and rolled back if a database constraint or selected hard rule fails.
A final audit includes integrity and foreign-key checks.
The generator also compares original records and requested final counts, catching trigger side effects.

Each table's report includes per-field generated counts, distinct counts, distinct fractions, fractions absent from the seed, and largest-value shares.
Text comparisons use the same normalization as uniqueness checks.
These metrics describe accepted candidates and do not prove semantic variety or correct correlations.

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
