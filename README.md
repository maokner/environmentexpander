<img src="assets/icon.svg" width="64" height="64" alt="">

# EnvironmentExpander

For the November 13 update, open the [interactive evidence demo](demos/hans-update/README.md).
It contains actual DeepSeek-generated retail and airline records, accounting checks, negative controls, provenance and the frozen run download.

Expand an existing SQLite environment using an editable recipe of generators and invariant templates.
The local workbench can recommend settings through Grok or Claude Code, generate more data, validate hard rules, and export clean and deliberately messy variants.

## Presentation

Open [the standalone HTML deck](expander/web/presentation.html) directly in a browser, or visit <http://192.168.1.75:8766/presentation.html> on the current LAN.
Use left and right arrows to navigate its 17 slides.
It includes use cases, browser and CLI walkthroughs, real Grok examples, the generation pipeline, and current limits.
The file has no external dependencies and also supports slide selection, touch swipes, fullscreen with F, and Print / PDF.

## Run the workbench

Requires Python 3.11 or newer.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/expander serve
```

Open <http://127.0.0.1:8765>.
With an existing environment managed by uv, use `uv pip install --python .venv/bin/python -e '.[dev]'`.

## Expand your SQLite database

1. Choose a `.sqlite`, `.sqlite3`, or `.db` file and click **Read database**.
   A standalone snapshot up to 20 MB is supported; checkpoint WAL databases before uploading.
   API documentation and JSON tool definitions are optional.
2. Select the tables to expand and enter **Rows to add**, or use a 2×, 5×, or 10× preset.
   Existing and final row counts are shown separately.
   Unselected tables keep their current size.
3. Click **Review expansion**.
   Read the plain-language generation summary and change field settings only where needed.
   New unique fields and references are prepared automatically; ordinary values are sampled from existing data.
4. Click **Create expanded database**, then **Download expanded database (.sqlite)**.
   The result is a separate copy; your source file and original records are preserved.

Choose **Try the example** to walk through the same steps with a ready-to-run rental database.
No AI account is needed for that example or for recipes using only programmatic generators.
If a required field has no sample values, the review step explains which generator needs attention.
Complex constraints may require custom generator settings before a build succeeds.

### Optional AI suggestions and custom rules

Choose **Suggest with Grok** on the review step for more varied text and proposed domain rules.
Grok must be installed and signed in on the server.
The suggestion keeps your chosen row counts, and you review its rules before generating.
Changing a rule clears its reviewed state.
The selected model and its generated settings are saved in the recipe, with no automatic provider fallback.
Claude Code is also selectable if that account has access.

Open **Customize fields** to edit generators, **Add rule** to choose one of six invariant templates, or **Add missing values** to configure a separate messy copy.
Random seeds, batch sizes, rule policy, and recipe import/export are under **Advanced settings & saved recipes**.
Drafts, completed results, and active job references are restored after a page refresh while their server artifacts remain available.

## Headless use

Use `--backend gateway` for generation through the shared API gateway.
See [gateway setup and the first checked batch](docs/gateway.md) for environment variables and commands.

The first real benchmark case is available at <http://192.168.1.75:8766/benchmark.html> on the LAN, or <http://localhost:8766/benchmark.html> on the server.
See [the benchmark case report](docs/benchmark-case.md) for source provenance, measured results, limitations, and reproduction commands.
The current benchmark presentation uses a real tau-bench retail task and generator v3, with the previous snapshot retained for comparison.
Its diversity section shows customer profiles, email-domain and format distributions, novel baskets, and generated examples linked to actual records.
The [retail PTC walkthrough](docs/retail-ptc.md) adds a labeled derived scenario, fresh direct-tool and PTC executions, comparison charts, model-written programs, and replay on fresh state.
Open `/benchmark.html#retail-ptc` to present it alongside the unchanged source benchmark.

For the earlier fixed car-rental PTC demonstration, see [the demo runbook](docs/ptc-demo.md).
Start `.venv/bin/expander serve --port 8766 --ptc-run runs/ptc-live` and open <http://localhost:8766/ptc.html> for the interactive demo.
Run `.venv/bin/expander ptc-demo runs/my-ptc-demo --backend grok` to create a dataset, execute six model-written tool programs, and export checked trajectory candidates.
Use `--scripted` for a labeled reference run without model calls, or `--replay runs/ptc-live` to execute the saved live programs again.

```sh
expander import prototype.sqlite runs/my-prototype --docs api.md --tools tools.json
expander recommend runs/my-prototype runs/recommended.json --backend grok
# Review the recipe, edit its generators, and set reviewed rules to confirmed=true.
expander build runs/my-prototype runs/recommended.json --output runs/builds
```

Use `--no-model` on `build` to prohibit text generation and mark semantic reviews as not run.
The starter recipe preserves existing table sizes; change the targets to add data.
JSON recipes are shared between the CLI and browser editor.

## Rules and outputs

Six templates cover value ranges, allowed values, relationships, field ordering, capacity, and plausibility review.
Existing SQLite constraints remain enforced independently of the editable rules.
See [docs/recipes.md](docs/recipes.md) for parameter meanings and generator behavior.

Each successful build contains:

- `clean.sqlite` and `messy.sqlite`.
- `recipe.json`, `report.json`, and `mess_manifest.json`.
- `manifest.json` with input and artifact hashes.
- Imported `docs.md` and `tools.json`, unchanged.
- `calls.jsonl` when generation or semantic review used the selected model backend.
- `environment.zip` containing the artifacts above.

Failed builds publish no package.
Inputs remain untouched, and generated databases must retain every original record.
Current mess injection only removes nullable text values from new records and records their previous values.
Semantic reviews are sampled assessments, not proof of dataset correctness.
Service code is not imported or executed; testing tool behavior needs a future harness adapter.

Imported snapshots, model logs, and outputs stay under `runs/` and are gitignored.
The browser stores its current recipe and sampled schema locally to restore the draft after refresh.
The workbench defaults to localhost and rejects cross-origin API calls.

## Access from another device

When the app runs on an SSH host, `127.0.0.1` in your browser refers to your own computer.
Bind the app to the server's LAN address instead:

```sh
expander serve --host 192.168.1.75 --backend grok
```

Then open <http://192.168.1.75:8765> from a device on the same network.
Substitute your server's current LAN address if it differs.
For a wildcard bind, explicitly allow the address or hostname you will use:

```sh
expander serve --host 0.0.0.0 --allow-host 192.168.1.75 --backend grok
```

Use this mode on a trusted LAN; the app has no login and can run model calls using the server's CLI account.
Host allowlisting and same-origin checks remain enabled.
If direct LAN access is blocked, keep the default localhost bind and forward the port from your own computer:

```sh
ssh -N -L 8765:127.0.0.1:8765 matt@192.168.1.75
```

Then open <http://127.0.0.1:8765> on your own computer.
Do not start a second server on the same port if a service is already running.

For a persistent user service, adapt the address and checkout path in [deploy/environmentexpander.service](deploy/environmentexpander.service), then install it:

```sh
mkdir -p ~/.config/systemd/user
cp deploy/environmentexpander.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now environmentexpander
journalctl --user -u environmentexpander -n 50
```

## Reproducible examples

```sh
expander example car-rental runs/rental
expander build runs/rental runs/rental/recipe.json --no-model
expander example capacity runs/workshop
expander build runs/workshop runs/workshop/recipe.json --no-model
expander example grok-text runs/text-example
expander build runs/text-example runs/text-example/recipe.json
```

The Grok example exercises text generation, semantic review, and deliberate missing descriptions.
See [examples/scaling/README.md](examples/scaling/README.md) for the inputs, expected checks, and live test results.

## Development

```sh
.venv/bin/python -m playwright install chromium
.venv/bin/python -m pytest -q
.venv/bin/ruff check expander tests
.venv/bin/ruff format --check expander tests
```

See [PLAN.md](PLAN.md) for current scope and remaining work.
