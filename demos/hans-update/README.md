# Hans update demo

Open [the standalone demo](dist/index.html) directly in a browser.
It works offline and embeds the actual November 13 retail/airline additions, reports and selected tasks.
The separate [frozen run ZIP](dist/frozen-evidence.zip) contains the full original and expanded state plus generation logs and source license.

The [hosted copy](https://environmentexpander-hans-nov13.mokner879362.chatgpt.site) is private to Matt, suitable for presenting over screen sharing.
Send the HTML file to Hans if he needs to explore it independently; no server, login or model key is required for the file.
The ZIP remains a separate file when sharing offline.

## Two-minute walkthrough

1. Start on Retail and select Maya Patel, then select another customer.
2. Follow an order's basket, payment and refund, and expand its complete record.
3. Switch to Airline and inspect a reservation's fare, passenger fees and linked flight.
4. Run the browser checks on unmodified data, then remove $1 from a payment and rerun.
5. Break a customer link and rerun to show a different rejection.
6. Explain the remaining review, reference testing and trainer integration steps.

This is an evidence explorer, not a live model solver.
The browser executes checks on the recorded additions and deliberately damaged copies.
The Python build separately verifies all 40 frozen file hashes, recomputes state digests, reruns custom audits, and compares every original row with expanded state.
The generation reports retain upstream schema validation and the explicit pending human-review status.
No task success, official benchmark result or trained weights are claimed for these new environments.

## Rebuild

From the repository root, with the original ignored run still present:

```sh
.venv/bin/python demos/hans-update/build.py
```

Alternatively extract `dist/frozen-evidence.zip` to a new directory and pass it as `--source`.
The source template is `src/index.html`; `dist/index.html` is the generated standalone artifact.
The hosting identity is preserved in `.openai/hosting.json`.
The Site source mirror is prepared separately from this repository and contains the same demo build.

## Design

The page uses an off-white research-workbench layout, green validation states, and large readable records.
The sequence is generated records, executable negative controls, the training path, then downloadable evidence.
Domain switching, customer selection and record expansion keep the presentation focused on actual data.
Motion is limited to record changes and control feedback, and respects reduced-motion preferences.
