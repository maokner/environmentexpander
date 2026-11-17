# Model-generated full-schema tau² records

This optional path asks the configured gateway to generate complete linked records for the supported retail and airline databases.
It is separate from the generic SQLite projection workflow and the no-model retail recombination path.
Set up the pinned source and worker using [the README](../README.md#expand-tau2-retail-and-get-executable-python-tools), and configure the gateway using [gateway.md](gateway.md).
The commands below spend model tokens and make no local inference calls.

## Generate one domain

```sh
runs/tau2-venv/bin/python -m expander.tau_expansion \
  --checkout runs/tau2-upstream --domain airline \
  --output runs/airline-generated --batches 2 --users-per-batch 4
```

Use `--domain retail` for complete model-written retail records.
Each accepted batch is checked against the typed upstream schema and the latest accumulated database.
Keys, ownership, financial histories, source preservation, available variants, and customer-quality requirements are validated before acceptance.
Rejected proposals and diagnostic feedback remain in the run directory.
Accepted checkpoints support `--resume`; changed source state, revision, domain, counts, or generator settings cannot be silently mixed into an old run.

The retail context rotates products and available variants, excludes unavailable variants, and tracks repeated baskets.
Customer quality requires fictional, non-placeholder email addresses, distinct full names, varied domains and formats, and coherent linked records.
Final reports include accepted-cohort distributions for names, geography, retail baskets/variants, or airline routes/cabins/passengers.
Measurements do not establish real-world plausibility, task difficulty, or an unrestricted semantic diversity guarantee.

## Publish and export tools

```sh
runs/tau2-venv/bin/python -m expander.environment publish \
  runs/airline-generated runs/airline-snapshot --checkout runs/tau2-upstream
.venv/bin/python -m expander.tool_adapter \
  --snapshot runs/airline-snapshot --checkout runs/tau2-upstream \
  --output runs/airline-tools
```

The publisher rejects invalid full-schema inputs and freezes the executable database, schemas, policy, license, source revision, and file hashes.
The exporter binds all registered tool schemas to the unchanged original implementations through the worker.
Generating valid data does not validate every task family or produce a trained model.
The current independent reward profile covers only selected cancellation/refund tasks.

## Larger two-domain runs

```sh
runs/tau2-venv/bin/python -m expander.tau_batch \
  --checkout runs/tau2-upstream --output runs/generated-cohorts \
  --customers 1000 --workers-per-domain 4
```

This is a model-backed workload and can make many calls.
Choose the size and concurrency deliberately and inspect the output validation before using it.
The combined runner targets the requested new customer count in each domain and retains every original record.
It writes checkpoint/progress files, validates the accumulated cohort, and freezes final artifacts only after both domains pass.
Never treat retained original benchmark tasks as newly generated task diversity or assume separate cohorts are disjoint without checking lineage and state.
