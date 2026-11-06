# EnvironmentExpander plan

## Status and next step

The product expands existing SQLite databases through a guided browser workflow or a saved JSON recipe.
The UI has four steps: upload a database, choose tables and new row counts, review generation settings, and download the result.
Optional model suggestions preserve the user's chosen table sizes and require review before generation.
Advanced field generators, rule parameters, missing-value injection, and recipe controls are available without crowding the initial workflow.

The current implementation includes:

- SQLite inspection with unique fields, nullable fields, and explicit or implicit foreign-key targets.
- Field generators, six rule templates, and a shared versioned recipe contract.
- Grok as the default model backend, with an explicit Claude option and no automatic fallback.
- Seed-preserving expansion, bounded retries, hard audits, semantic samples, and exact mess manifests.
- Recipe export, result downloads, local draft/result restoration, and observable background jobs.
- Reproducible examples, a standalone HTML presentation, and an optional LAN user service.

Next: validate a real prototype handoff and identify the dependent generators and tool behavior checks it needs.

## Boundaries

- Tool definitions and docs are copied unchanged; service implementations are not imported or executed.
- SQLite constraints remain enforced; model-written executable code or SQL is never accepted.
- Semantic review samples at most 30 rows per rule and does not repair records automatically.
- Capacity checks are grouped totals; temporal overlap needs a specialized future template.
- Cyclic table dependencies and BLOB-valued samples are unsupported.
- Structured fields are generated independently; text receives the candidate row as context.
- UI uploads are limited to 20 MB, and the source must be a standalone SQLite snapshot.
- Fresh model output can vary; model responses are logged but not cached.
- Background jobs do not survive server restart.
- Complex domain constraints may require custom recipe settings before a build can succeed.

## Remaining work

- [ ] Add dependent generators for correlated structured fields and temporal inventory.
- [ ] Define a harness contract for executing service behavior tests.
- [ ] Add model response caching and durable resumable jobs.
- [ ] Extend supported mess kinds while retaining exact change accounting.
