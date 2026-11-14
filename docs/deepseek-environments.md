# DeepSeek environment expansion

The generator writes complete new records for the maintained tau retail and airline domains through the `gateway` backend.
This differs from the earlier rental pilot, where the environment was expanded programmatically and DeepSeek wrote solutions.
Model-written records are checked and staged for human review before reference replay or fresh-model solving.

## Source and runtime

The initial pilot pins `sierra-research/tau2-bench` revision `c06b07dd7c4d4ec61ba6ff9bcdf0b15dd7ef36d4`, whose package version is `2.0.0`.
This is the maintained successor repository; it is distinct from this project's original tau-bench adapter.
The source is under `runs/tau2-upstream` and its MIT license is copied into each generated environment.
The isolated Python 3.13 environment is under `runs/tau2-venv`.
Upstream package imports require `audioop-lts` on Python 3.13 even for this text-only path.
No local model runs or compute provisioning are involved.

To recreate the runtime:

```sh
git clone https://github.com/sierra-research/tau2-bench.git runs/tau2-upstream
git -C runs/tau2-upstream checkout c06b07dd7c4d4ec61ba6ff9bcdf0b15dd7ef36d4
uv venv runs/tau2-venv --python 3.13
uv pip install --python runs/tau2-venv/bin/python -e runs/tau2-upstream -e . audioop-lts
```

Skip the clone and environment creation if those paths already exist.
The generator checks that the imported domain schema belongs to the requested clean source checkout and records its revision.
Domain imports are serialized because the upstream package initializer imports both domains through a registry.

## Generate the larger batch

The scalable runner targets 1,000 new customers in each domain.
Retail adds 2,000 orders; airline adds 1,000 flights and 1,000 reservations.
Both retain every original source record and the selected unchanged source tasks.
These are 6,000 added records across two domain datasets, pending human review and later solver checks.

Configure the gateway using the instructions below, then run:

```sh
runs/tau2-venv/bin/python -m expander.tau_batch --checkout runs/tau2-upstream --output runs/deepseek-envs-20261113-1000 --customers 1000 --workers-per-domain 8
```

The runner uses ten customers per batch and at most eight concurrent generation calls per domain.
It validates proposed additions against the latest accepted state before committing a batch.
Accepted checkpoints let the same command resume after an interruption without repeating accepted model calls.
Resume rejects a changed upstream revision, source state, domain, batch count or per-batch count.
Rejected proposals and feedback remain alongside successful batches.
Retry prompts include the rejected proposal so the model can correct its actual error.
Schemas that fail before a validated response is returned may leave only an error receipt.
No accepted record is silently repaired.

The retail prompt rotates the catalog beyond the first ten batches and includes previously used relevant baskets to avoid repetition.
Customer quality is checked before each batch can be accepted.
Email addresses must be syntactically valid and unique across the entire run.
Placeholder domains such as example.com, example.org, example.net and their subdomains are rejected.
Ten-customer batches require at least four domains, no domain above 40%, and at least three distinct name-derived email formats.
Smaller batches require a different domain per customer and up to three formats.
Full names must be unique across the run even when ZIP codes differ.
Failed quality checks feed the existing reject-and-retry flow; the pipeline never rewrites model output to pass.
Start a fresh output directory for the revised pipeline because old placeholder-email checkpoints do not satisfy these checks.
Use fictional contact fields only; generation does not send or verify email.
The model still writes customer identities, addresses, baskets, histories, flights, prices and related records.
Known generated identities are supplied as exclusions, and full-name uniqueness is enforced separately.

A final manifest freezes file-byte hashes and runtime versions after both domains pass combined validation.
Progress is published under each domain's `progress.json` for the local demo.
No reference solver, known-solution replay or training runs as part of generation.

## Generate a small review batch

Configure the gateway with [the gateway instructions](gateway.md).
The larger output allowance accommodates complete linked records and the model's reasoning tokens.

```sh
export EXPANDER_GATEWAY_MODEL=deepseek-flash
export EXPANDER_GATEWAY_MAX_TOKENS=16384
runs/tau2-venv/bin/python -m expander.tau_expansion --checkout runs/tau2-upstream --domain retail --batches 3 --output runs/new-retail-expansion
runs/tau2-venv/bin/python -m expander.tau_expansion --checkout runs/tau2-upstream --domain airline --batches 3 --output runs/new-airline-expansion
```

Use a new destination for every run.
Each retail batch requests two users and four orders while preserving the existing catalog.
Each airline batch requests two users, two flights, and two reservations.
The model chooses the new identities, addresses, emails, histories, baskets, prices, flight details, and relationships within the supplied constraints.
Names, prices, and substantive records are not supplied by a deterministic expansion algorithm.
ID namespaces and source examples constrain the output to avoid collisions and unsupported schema changes.

Up to five attempts are allowed per batch invocation.
Accepted checkpoints survive a resumed invocation.
Failed semantic proposals and their diagnostic reports are retained, and validation feedback is sent back to the same selected model.
Accepted records are not silently repaired.
Schema-invalid responses can fail before a complete proposal is retained.
No provider fallback occurs.

## What is checked

The source domain's Pydantic database model validates each generated batch and the combined environment.
Additional code checks ID collisions, user ownership and backreferences, unique emails and name/ZIP identities, and preserved original rows.
Retail checks cover catalog references, exact item options and prices, novel baskets, payment totals, refunds to the original methods, and shipment coverage and tracking uniqueness.
Airline checks cover airport references, flight dates, available seat counts, cabin fares, itinerary connections, passenger dates, and payment totals including baggage and insurance.
Seat counts represent remaining availability; the source schema does not provide a total-capacity ledger, so this does not prove physical seat-capacity consistency.
These checks cover the narrow first-pilot contract rather than every possible domain invariant.

## Review artifacts

Each environment contains:

- `review.md`: generated customer and transaction summaries plus limitations.
- `additions.json`: only the model-generated records.
- `original.json` and `expanded.json`: original and combined database snapshots.
- `schema.json`, `tools.json`, `policy.md`, and `source-license.txt`: execution context and provenance.
- `tasks.json`: three unchanged source training tasks, selected using the source training split.
- `report.json`: hashes, record counts, checks, attempts, and the pending review state.
- `batch-*/calls.jsonl`, `proposal.json`, and `validation.json`: generation provenance and accepted or rejected schema-valid proposals.

The first pilot is under `runs/deepseek-envs-20261113-001`.
It generates environment variations, not a new task distribution or training-ready trajectory dataset.
Original records remain unchanged, but new rows can affect query results and may be irrelevant to a selected task.
Airline search alternatives can change when new flights are added.

## After review

The next stage requires Matt's acceptance of the generated environments.
Then replay the known solutions on fresh original and expanded state and run a separate reference-model solver against the same tasks.
Use the source task criteria and independent state checks to evaluate outcomes; a model's claim of success is insufficient.
An independent DeepSeek context is a valid first reference run, while a different model can later provide an additional check.
Keep replay success, fresh-solver success, data plausibility, and eventual training results separate.
This generator does not launch those tests or mark a dataset approved.
