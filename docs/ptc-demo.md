# Today's PTC demo

Show a small database becoming a usable tool environment, then show a model-written program producing a verified booking.
The demo uses one fixed car-rental domain and runs independently of other projects.

## Local website

Open <http://localhost:8766/ptc.html> while the demo server is running.
Choose a task and press **Run task** to execute its saved model program against a fresh database copy.
Inspect the actual tool arguments and outputs, the verified result, or download that execution's trace.
**Explore the database** shows the vehicle and booking records and offers a SQLite download.
The page replays saved programs without making new model calls.

To start the server:

```sh
.venv/bin/expander serve --port 8766 --ptc-run runs/ptc-live
```

## Outstanding requests from Hans

In the [November 6 meeting](https://notes.granola.ai/d/64cff79d-0510-4c4a-b365-78c9ba93b63b), Hans asked for diversity across meaningful attributes rather than names alone, around 22:04.
Around 24:32, he asked how the approach would handle unfamiliar backend schemas beyond predefined value lists.
Around 33:45, he proposed a team evaluation using 20 queries with their environments from each of two benchmarks, for 40 cases in total.
Around 34:33, he suggested using the supplied gateway for dataset generation and a separate model to evaluate the resulting environments and verifiers.
The six fixed car-rental tasks do not fulfill that benchmark evaluation or demonstrate generalization to unfamiliar schemas.
Those items remain deferred under the smaller demo scope.
Xuzhong's environment linking and task chaining were a separate workstream, not an integration implemented here.

## Open the saved result

Start with [the walkthrough](../runs/ptc-demo-today/demo.md).
It contains the request, actual Grok-written code, executed tool results, final response, and task checks.
The live run is saved in `runs/ptc-live`; the checked replay is in `runs/ptc-demo-today`.

The environment has 200 vehicles and 100 bookings.
Vehicles include 100 compacts, 62 SUVs, and 38 vans, with daily prices between $60.64 and $249.65.
Bookings last between one and ten days; 76 are confirmed and 24 are cancelled.
There are no overlapping confirmed bookings or foreign-key errors.

The expander adds 197 vehicles while preserving the original three vehicles and booking.
A separate deterministic setup step creates 99 bookings through the booking tool and cancels 24 of them.
This history setup is specific to the demo.
It is not a new general-purpose expansion feature.

## Present in three minutes

1. Describe the input: three vehicles and one booking in SQLite.
2. Show `runs/ptc-demo-today/dataset.json` and the expanded database at `runs/ptc-demo-today/environment.sqlite`.
3. Open the walkthrough and explain the request to book a compact under $90 per day.
4. Follow the code: search returns vehicles, the code chooses the cheapest, quotes its price, then books that returned vehicle ID.
5. Show the executed result: vehicle 86 at $60.64 per day, three days for $181.92, booking 101 confirmed.
6. Show the six checks: four successful bookings and two no-match cases, all passing.
7. Open `training-candidates.jsonl` to show the request, program, execution output, and final response as a candidate training conversation.

Each task starts from its own database copy.
The verifier independently checks eligibility, cheapest selection, dates, persisted booking, reported total, unchanged original records, and tool arguments.
Every task also rejects a no-op control.

## Run it during the demo

This command reuses the saved Grok programs, creates a fresh environment, and really executes the tools and checks again.
It does not call a model.
Choose a new destination for each run.

```sh
.venv/bin/expander ptc-demo runs/ptc-on-stage --replay runs/ptc-live
```

To generate fresh programs with Grok instead:

```sh
.venv/bin/expander ptc-demo runs/ptc-fresh --backend grok
```

For a reference run without model calls or model provenance:

```sh
.venv/bin/expander ptc-demo runs/ptc-reference --scripted
```

Scripted runs are labeled and produce no training candidates.
Model failures remain in the saved trajectories and are excluded from the training candidate export.
The command exits unsuccessfully if any task fails.
It never substitutes another model backend.

## Artifacts

- `demo.md`: readable walkthrough of the first case and results for all six.
- `environment.sqlite`: shared initial state, before task execution.
- `dataset.json`: counts, distributions, checks, and environment hash.
- `tasks.json`: fixed requests and task parameters.
- `programs.json`: generated or scripted programs.
- `tools.txt`: tool documentation and permitted program syntax.
- `report.json`: verification outcomes and no-op controls.
- `trajectories.jsonl`: all programs, actual tool calls, results, errors, and provenance.
- `training-candidates.jsonl`: passing model-generated conversations, including the code-execution tool declaration.
- `rental-*/environment.sqlite`: each task's persisted final state.
- `rental-*/trajectory.json`: each task's full trace.
- `calls.jsonl`: model prompt, structured response, and reported usage for a fresh model run.

## What this establishes

The model wrote programs that used outputs from earlier tool calls to make later tool calls against a real database.
All six fixed requests passed outcome checks in the live run and saved-program replay.
Programs run in a bounded Python interpreter supporting assignments, conditionals, subscripts, literals, and the three documented tools.
The interpreter does not execute arbitrary Python, imports, SQL, or shell commands.
The final response is rendered from execution output rather than generated by a second model call.

This is a demonstration of producing checked PTC trajectories.
The requests and tool sequence are deliberately simple and specified in the prompt.
It does not establish broad task-solving ability or any post-training improvement.
Before training, select the model and trainer, convert the candidate conversations to its format, produce a larger task set, and keep evaluation tasks separate.
