# Held-out rule discovery, November 19

This experiment measures how well the product's recommendation step proposes domain rules for a schema it has never seen.
The results are summarized in [the acceptance notes](../../docs/acceptance-2026-11-19.md#3-held-out-rule-discovery).

## Files

- `build_fixture.py` builds the community-garden allotment SQLite fixture with five tables.
- `docs.md` is the handbook given to the model.
- `expected-rules.json` is the held-out key: 16 expected rules, 6 seed traps and scoring notes.

The key and builder were copied here only after scoring.
Their hashes match the ones frozen in `runs/discovery-20261119/freeze-0-before-model.json` before any model call.

## Protocol

1. The fixture, handbook and key were written before any model call.
   The fixture seed satisfies every expected rule and also shows six patterns that hold in the seed but are false, such as a single season.
2. `freeze` hashed the key, the builder, the model inputs and the recommender source.
3. `propose` ran the ordinary `expander recommend` step through the configured gateway, at most six runs with bounded attempts.
   The model saw the schema, five sample rows per table, the handbook and the starter recipe, and never the key.
   Raw proposals, including schema-invalid outputs and their usage, were frozen before review.
4. A fresh-context reviewer with no access to the key edited the raw proposal into a reviewed recipe, built it with the product and logged every decision.
   The reviewed recipe and log were frozen before scoring.
5. `score` compared frozen proposals and the reviewed recipe with the key.
   A proposal only counts as a hit when its template encodes the rule's meaning, so a misbound template is malformed and a rule with no key match is false.
   Declared foreign keys are excluded from scoring because the starter recipe already contains them.
6. `validate` rebuilt the reviewed recipe, ran independent SQL checks for all 16 key rules, and applied one deliberate corruption per critical rule to generated records only.

Reproduce scoring and validation from the frozen receipts with:

```sh
.venv/bin/python scripts/discovery_experiment.py score
.venv/bin/python scripts/discovery_experiment.py validate
```

## Caveats

- The key, fixture and handbook were written by the same agent that ran the experiment, so they are held out from the model but not independent of the experimenter.
- The reviewer was an AI subagent rather than a human domain reviewer.
- Eight of eighteen attempts were lost before rejected outputs were logged, so their usage is unknown.
- Ten captured proposals give wide intervals, and one fixture cannot estimate performance across schemas.
