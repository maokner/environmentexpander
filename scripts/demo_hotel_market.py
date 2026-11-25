"""Build a small hotel database and show the difference between a valid key and an eligible city."""

import argparse
import csv
import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from tempfile import mkdtemp
from time import perf_counter


def cli(*args, expected=0):
    result = subprocess.run(
        [sys.executable, "-m", "expander.cli", *map(str, args)],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != expected:
        raise RuntimeError(result.stderr or result.stdout)
    return result.stdout


def write_recipe(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compare-model", action="store_true", help="Run a fresh gateway baseline")
    args = parser.parse_args()
    runs = Path("runs")
    runs.mkdir(exist_ok=True)
    work = Path(mkdtemp(dir=runs, prefix="hans-hotel-"))
    print(f"Demo files: {work}", flush=True)
    run_hotel_demo(work, compare_model=args.compare_model)


def run_hotel_demo(work, *, compare_model=False):
    env = work / "environment"
    with sqlite3.connect(work / "catalog.sqlite") as db:
        db.executescript("""
            CREATE TABLE cities(id INTEGER PRIMARY KEY, name TEXT NOT NULL, country TEXT NOT NULL);
            CREATE TABLE bookings(id INTEGER PRIMARY KEY, market TEXT NOT NULL CHECK(market='US'),
                city_id INTEGER NOT NULL REFERENCES cities(id),
                nights INTEGER NOT NULL CHECK(nights BETWEEN 1 AND 7));
            INSERT INTO cities VALUES (1,'Seattle','US'),(2,'Toronto','CA'),(3,'Atlanta','US'),
                (4,'London','GB'),(5,'Chicago','US'),(6,'Miami','US');
            INSERT INTO bookings VALUES (1,'US',1,2);
        """)
        print(
            "City catalog:",
            ", ".join(
                f"{n} ({c})" for n, c in db.execute("SELECT name,country FROM cities ORDER BY id")
            ),
        )
    cli("import", work / "catalog.sqlite", env)
    recipe_path = env / "recipe.json"
    recipe = json.loads(recipe_path.read_text())
    bookings = next(e for e in recipe["entities"] if e["table"] == "bookings")
    bookings["target_count"] += 15
    bookings["generators"].update(
        city_id={"kind": "bound"},
        market={"kind": "choice", "values": ["US"]},
        nights={"kind": "integer", "min": 1, "max": 7},
    )
    recipe["eligible_references"] = [
        {
            "id": "hotel-market",
            "table": "bookings",
            "target_table": "cities",
            "fields": {"city_id": "id"},
            "match": {"market": "country"},
            "source": "documented",
            "evidence": "This hotel program books only cities in its US market.",
            "confirmed": True,
            "scope": "seed",
        }
    ]
    recipe["batch_size"] = 15
    write_recipe(recipe_path, recipe)
    summary = {}
    for mode in ["programmatic", "model"] if compare_model else ["programmatic"]:
        path = recipe_path
        flags = ["--no-model"]
        if mode == "model":
            path = work / "model-recipe.json"
            recipe["backend"] = "gateway"
            recipe["eligible_references"] = []
            bookings["generators"].update(city_id={"kind": "model"}, nights={"kind": "model"})
            bookings["generation_groups"] = [
                {
                    "mode": "model",
                    "fields": ["city_id", "nights"],
                    "guidance": "Choose only cities matching the booking market from the catalog: "
                    "1 Seattle US, 2 Toronto CA, 3 Atlanta US, 4 London GB, 5 Chicago US, 6 Miami US. "
                    "Vary cities and choose stays of one through seven nights.",
                }
            ]
            write_recipe(path, recipe)
            flags = []
        start = perf_counter()
        build = json.loads(cli("build", env, path, "--output", work / mode, *flags))
        elapsed = perf_counter() - start
        folder = work / mode / build["id"]
        clean = folder / "clean.sqlite"
        # Evaluate both arms against the SAME reviewed policy, regardless of generation method.
        audit = json.loads(cli("audit", env, recipe_path, clean))
        with sqlite3.connect(clean) as db:
            rows = db.execute("""SELECT b.id,c.name,c.country,b.nights FROM bookings b
                JOIN cities c ON b.city_id=c.id WHERE b.id>1 ORDER BY b.id""").fetchall()
            assert len(rows) == 15 and all(c == "US" and 1 <= n <= 7 for _, _, c, n in rows)
            assert len({city for _, city, _, _ in rows}) >= 2 and audit["hard_pass"]
        calls = folder / "calls.jsonl"
        entries = [json.loads(s) for s in calls.read_text().splitlines()] if calls.exists() else []
        assert bool(entries) == (mode == "model")
        usage = {
            k: sum(entry["usage"][k] for entry in entries)
            for k in ("prompt_tokens", "completion_tokens", "total_tokens")
        }
        summary[mode] = dict(
            accepted=len(rows),
            cities=len({r[1] for r in rows}),
            calls=len(entries),
            seconds=round(elapsed, 3),
            **usage,
        )
        write_recipe(work / "measurement.json", summary)
        print(f"{mode}: {json.dumps(summary[mode])}", flush=True)
        if mode == "programmatic":
            with (work / "bookings.csv").open("w", newline="") as sample:
                writer = csv.writer(sample)
                writer.writerow(["id", "city", "country", "nights"])
                writer.writerows(rows)
            print("New bookings (id, city, country, nights):")
            for row in rows:
                print(*row, sep=" | ")
            corrupt = work / "wrong-city.sqlite"
            shutil.copyfile(clean, corrupt)
            with sqlite3.connect(corrupt) as db:
                db.execute("UPDATE bookings SET city_id=2 WHERE id=?", (rows[0][0],))
                assert not db.execute("PRAGMA foreign_key_check").fetchall()
            failed = json.loads(cli("audit", env, recipe_path, corrupt, expected=1))
            assert not failed["joined"]["hard_pass"]
            write_recipe(work / "wrong-city-audit.json", failed)
            print(
                "Changed one booking to Toronto. SQLite FK errors: 0. Market audit: FAIL (expected)."
            )


if __name__ == "__main__":
    main()
