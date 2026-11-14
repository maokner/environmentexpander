# Local research walkthrough for Hans

Open <https://test.matusha.xyz>.
The application runs on Matt's machine at `127.0.0.1:8767`, behind a dedicated Cloudflare Tunnel.
The website is served locally and does not depend on ChatGPT Sites.
Use `test.matusha.xyz` for this project's tunnel hosting.

## Walkthrough

1. **Generated environments:** inspect DeepSeek-written customers and their linked orders or reservations, search the full cohort, and run actual Python data checks against unmodified or deliberately damaged copies.
2. **Rollouts and evaluation:** execute scripted direct/PTC actions through the real retail adapter and upstream tools, inspect state/reset checks, and reject fabricated success or unauthenticated cancellation.
3. **Training framework:** inspect the TRL/verl decision, SFT versus GRPO requirements, episode contract, implementation status and proposed configuration.
4. **Sandbox and limits:** execute fixed interpreter controls and inspect the real restricted Docker command-builder output.
5. **Dataset admission:** exercise actual review, fresh-solver, artifact-binding and split checks with clearly labeled synthetic metadata controls.
6. **Code and evidence:** inspect the implementation and validation receipts, plus recorded model-written rental programs and downloadable generation artifacts.

The customer browser uses stable fictional email substitutions with varied providers and name-derived formats.
These substitutions appear consistently in the list, search, details and customer JSON.
The page labels this presentation change; downloaded frozen artifacts and data validation retain the original generated records.
Generation is stopped while customer quality is revised.

The newer generated environments remain pending human approval and separate reference-model testing.
Live rollout controls use the earlier derived original tau-bench scenario and scripted actions, not model-generated attempts against the pending-review environments.
The sandbox worker and trainer execution remain pending; the demo shows the implemented interpreter and tested container command builder.
No public endpoint accepts arbitrary code, calls a model, launches a container or modifies the recorded datasets.

## Run locally

From the repository root:

```sh
.venv/bin/python demos/hans-update/serve.py --port 8767
```

The default source is `runs/deepseek-envs-20261113-1000`.
While the larger batch is incomplete, the page reports accepted progress and shows the last completed pilot with an explicit label.
When a domain finishes, the page switches to its completed larger dataset.
Use `--source` to select another completed run.
The gateway pilot and original retail adapter demonstration also require their existing artifacts under `runs/`.

Persistent services are defined in `deploy/environmentexpander-demo.service` and `deploy/environmentexpander-demo-tunnel.service`.
The tunnel configuration and credentials live outside the repository under `~/.config/environmentexpander/cloudflared/`.
The tunnel routes `test.matusha.xyz` to `http://127.0.0.1:8767`.

```sh
systemctl --user status environmentexpander-demo environmentexpander-demo-tunnel
journalctl --user -u environmentexpander-demo -n 50
```

## Freeze and package

After both domains complete, create the checked evidence archive:

```sh
.venv/bin/python demos/hans-update/build.py
```

The packager verifies all manifest hashes, recomputes state digests, reruns custom audits and checks that expanded state equals original plus additions.
It writes `dist/frozen-evidence.zip` for preservation in GitHub.
The archive includes databases, additions, generation attempts, accepted checkpoints, validation, tasks, tools, policies, runtime versions and source licenses.
Extract it to restore the recorded data on another machine.

## Design

A restrained research workbench puts generated data, runnable checks and implementation status in separate navigable views.
Customer selection, trace expansion and direct/PTC comparisons connect each claim to inspectable data or code.
The layout adapts to desktop and mobile and respects reduced-motion preferences.
