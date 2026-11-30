"""Build the allotment fixture. Its seed satisfies every expected rule and shows each trap."""

import random
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

SCHEMA = """
CREATE TABLE garden (
  garden_id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  borough TEXT NOT NULL,
  water_source TEXT NOT NULL,
  cultivable_sqm REAL NOT NULL
);
CREATE TABLE gardener (
  gardener_id INTEGER PRIMARY KEY,
  full_name TEXT NOT NULL,
  borough TEXT NOT NULL,
  membership TEXT NOT NULL,
  joined_on TEXT NOT NULL
);
CREATE TABLE plot (
  plot_id INTEGER PRIMARY KEY,
  garden_id INTEGER NOT NULL REFERENCES garden(garden_id),
  label TEXT NOT NULL,
  area_sqm REAL NOT NULL,
  raised_bed INTEGER NOT NULL,
  status TEXT NOT NULL,
  UNIQUE (garden_id, label)
);
CREATE TABLE assignment (
  assignment_id INTEGER PRIMARY KEY,
  plot_id INTEGER NOT NULL REFERENCES plot(plot_id),
  gardener_id INTEGER NOT NULL REFERENCES gardener(gardener_id),
  season INTEGER NOT NULL,
  start_on TEXT NOT NULL,
  end_on TEXT NOT NULL,
  fee_paid REAL NOT NULL
);
CREATE TABLE harvest_log (
  log_id INTEGER PRIMARY KEY,
  assignment_id INTEGER NOT NULL REFERENCES assignment(assignment_id),
  logged_on TEXT NOT NULL,
  crop TEXT NOT NULL,
  weight_kg REAL NOT NULL
);
"""

BOROUGHS = ["Northgate", "Eastmere", "Southbank", "Westfield"]
GARDENS = [
    ("Linden Row", "Northgate", "mains"),
    ("Quarry Steps", "Eastmere", "rain_tank"),
    ("Millpond", "Southbank", "mains"),
    ("Heron Flats", "Westfield", "rain_tank"),
    ("Kiln Yard", "Northgate", "rain_tank"),
    ("Orchard Lane", "Southbank", "mains"),
]
FIRST = [
    "Ada",
    "Bram",
    "Cleo",
    "Dev",
    "Edda",
    "Faye",
    "Gil",
    "Hana",
    "Ivo",
    "Juno",
    "Kai",
    "Lior",
    "Mira",
    "Noor",
    "Otto",
    "Pia",
    "Quinn",
    "Rafe",
    "Sana",
    "Tove",
]
LAST = [
    "Ashby",
    "Brandt",
    "Corwin",
    "Dahl",
    "Ekwueme",
    "Farrow",
    "Grieve",
    "Hollis",
    "Ingram",
    "Jovic",
    "Kerrigan",
    "Lund",
]
CROPS = ["courgette", "runner beans", "potatoes", "tomatoes", "kale", "onions", "rhubarb", "squash"]


def build(path):
    rng = random.Random(7)
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    plots = []
    for garden_id, (name, borough, water) in enumerate(GARDENS, start=1):
        areas = [round(rng.uniform(8, 48), 1) for _ in range(10)]
        cultivable = round(sum(areas) * rng.uniform(1.05, 1.25), 1)
        db.execute(
            "INSERT INTO garden VALUES (?,?,?,?,?)", (garden_id, name, borough, water, cultivable)
        )
        for index, area in enumerate(areas, start=1):
            plots.append(
                [
                    None,
                    garden_id,
                    f"{'ABCDEF'[garden_id - 1]}{index}",
                    area,
                    rng.choice([0, 1]),
                    "open",
                    borough,
                ]
            )
    for plot_id, plot in enumerate(plots, start=1):
        plot[0] = plot_id
    gardeners = []
    for gardener_id in range(1, 41):
        name = f"{FIRST[(gardener_id * 7) % len(FIRST)]} {LAST[(gardener_id * 5) % len(LAST)]}"
        borough = BOROUGHS[gardener_id % 4]
        membership = "senior" if gardener_id % 4 == 3 else "standard"
        joined = date(2018, 1, 1) + timedelta(days=rng.randint(0, 6 * 365))
        gardeners.append((gardener_id, name, borough, membership, joined.isoformat()))
    db.executemany("INSERT INTO gardener VALUES (?,?,?,?,?)", gardeners)
    # Season 2025 only. Each assigned plot has one gardener from the garden's borough.
    rng.shuffle(plots)
    assignments, logs = [], []
    held = 0
    for plot in plots:
        if held < 50:
            local = [g for g in gardeners if g[2] == plot[6]]
            gardener = rng.choice(local)
            plot[5] = "assigned"
            start = date(2025, 3, 1) + timedelta(days=rng.randint(0, 45))
            end = date(2025, 10, 15) + timedelta(days=rng.randint(0, 46))
            fee = 30.0 if gardener[3] == "senior" else 60.0
            assignment_id = len(assignments) + 1
            assignments.append(
                (assignment_id, plot[0], gardener[0], 2025, start.isoformat(), end.isoformat(), fee)
            )
            for _ in range(rng.choice([0, 2, 3, 4, 5, 6, 9])):
                day = start + timedelta(days=rng.randint(30, (end - start).days))
                logs.append(
                    (
                        assignment_id,
                        day.isoformat(),
                        rng.choice(CROPS),
                        round(rng.uniform(0.2, 11.8), 1),
                    )
                )
            held += 1
        else:
            plot[5] = rng.choice(["open", "fallow"])
    plots.sort()
    db.executemany("INSERT INTO plot VALUES (?,?,?,?,?,?)", [tuple(p[:6]) for p in plots])
    db.executemany("INSERT INTO assignment VALUES (?,?,?,?,?,?,?)", assignments)
    logs.sort(key=lambda row: (row[1], row[0]))
    db.executemany(
        "INSERT INTO harvest_log VALUES (?,?,?,?,?)",
        [(i, *row) for i, row in enumerate(logs, start=1)],
    )
    db.commit()
    db.close()


if __name__ == "__main__":
    target = Path(sys.argv[1])
    target.unlink(missing_ok=True)
    build(target)
