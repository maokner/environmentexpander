# SQLite expansion demo for Hans

Allow three minutes.
Use the project checkout on computa.
The hotel fixture is synthetic and starts with six cities and one booking.
The only documented business rule is that bookings in the US program must use US cities.

## 1. Show the database and the failure

```sh
cd /home/matt/environmentexpander
.venv/bin/python scripts/demo_hotel_market.py
```

Point out Toronto and London in the source catalog.
The recipe matches the booking market to the city's country before drawing a city.
The command prints 15 new bookings and writes them to `bookings.csv` in the directory printed on the first line.
Show one row, then the list of eligible cities represented across the full sample.

The last line is the deliberate failure.
The demo changes one generated booking to Toronto in a disposable database.
Toronto has a valid city ID, so SQLite finds zero foreign-key violations.
The recipe audit finds one market violation.
Removing the market rule lets the same edit pass the audit.
Someone still has to supply or confirm that policy.

## 2. Show the token receipt

Open `runs/hans-hotel-g_rwubog/measurement.json` on computa.
In the measured rehearsal, DeepSeek Flash chose the city ID and length of stay for 15 bookings in one batch.
The gateway reported 1,393 input tokens and 244 output tokens.
The programmatic recipe added the same number of bookings using zero model calls.
Both builds used deterministic IDs, covered all four eligible cities, and passed the same independent SQL checks and reviewed audit.
The 1,637-token difference applies to this batch and includes model-request overhead.
The gateway returned no dollar charge.

Use the saved receipt in the meeting.
To repeat the comparison later with the configured gateway, run:

```sh
.venv/bin/python scripts/demo_hotel_market.py --compare-model
```

## 3. Show what transfers to real data

Open `runs/hans-relational-rehearsal-20261118/verification.json` on computa.
In Chinook, invoice 413 has nine line items, a stored total of 8.91, and an independently summed total of 8.91.
The expansion added 100 invoices and 500 lines, with one to fourteen lines per invoice.
All new totals reconciled, all new line prices matched the catalog, and the additions left seed invoices intact.

The tau² telecom projection added 20 bills and 50 bill items.
Three new bills legitimately had no items under the reviewed probe policy.
The banking projection added 100 payments tied to the correct account owners.
The independent verifier caught eight deliberate corruptions across the three fixtures.
The repair-shop regression separately exercises retries and rollback.

To rebuild these receipts offline in a fresh output directory:

```sh
.venv/bin/python scripts/verify_sqlite_bundles.py runs/dataset-audit-IMGuNesM "$(mktemp -d runs/hans-rebuild-XXXXXXXX)/receipts"
```

The hotel demo creates its own fixtures.
The three-dataset verification uses the saved audit inputs on computa.
These experiments establish single-level parent-child consistency for the reviewed rules.
Nested ownership, native tau² round trips for these projections, and cost at production scale still need separate verification.
