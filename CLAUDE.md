# EnvironmentExpander

Expands an existing working SQLite environment using a reviewed recipe.
The browser workflow is upload, choose size, review and generate, then download.
Keep the first-time path usable with a SQLite file alone.
Put optional settings and implementation details behind clear secondary controls.

## Start of every session

1. Read [PLAN.md](PLAN.md), starting with "Status and next step".
2. Use [README.md](README.md) for run commands and [docs/recipes.md](docs/recipes.md) for the implemented contract.
3. Update the plan status and next step before ending a work session.

## Rules

- Model steps run through the explicitly selected subscription CLI, Grok by default; never silently fall back to another provider.
- `expander/model_cli.py` is the only place that starts model CLIs.
- No API keys or other credentials in the repo.
- No local ML models; similarity and diversity metrics must be lexical.
- Preserve imported schemas, tool definitions, docs, and seed records.
- Model output selects and configures known validators; never execute model-written code or SQL.
- Recommendations cannot confirm their own inferred rules.
- Deliberate mess requires an exact change manifest and must not hide accidental defects.
- Never loosen an audit threshold to make a build pass.
- Build outputs, imported databases, and model logs go under gitignored `runs/`.
- Do not import from or depend on the teammate's Bench / seedbench repository layout.
- Service behavior tests need an explicit harness contract; database validation is not a tool behavior test.

## Verification

```sh
.venv/bin/python -m pytest -q
.venv/bin/ruff check expander tests
.venv/bin/ruff format --check expander tests
```

## Writing

- Never use the em dash.
- In Markdown, write one full sentence per line.
- Never add agent co-author lines to commit messages.
