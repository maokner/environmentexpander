"""A small existing environment that runs without a model subscription."""

import sqlite3

from .recipe import starter
from .spec import Generator, Rule


def create(path):
    with sqlite3.connect(path) as db:
        db.executescript("""
        PRAGMA foreign_keys=ON;
        CREATE TABLE vehicles (
          id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
          category TEXT NOT NULL CHECK(category IN ('compact','van','suv')),
          daily_rate REAL NOT NULL CHECK(daily_rate > 0), description TEXT
        );
        CREATE TABLE bookings (
          id INTEGER PRIMARY KEY, vehicle_id INTEGER NOT NULL REFERENCES vehicles(id),
          start_date TEXT NOT NULL, end_date TEXT NOT NULL CHECK(end_date > start_date),
          status TEXT NOT NULL CHECK(status IN ('confirmed','cancelled'))
        );
        INSERT INTO vehicles VALUES
          (1,'Honda Odyssey','van',190,'Eight seats and room for luggage.'),
          (2,'Toyota Corolla','compact',85,'A compact car for city trips.'),
          (3,'Toyota RAV4','suv',125,'Five seats with extra cargo space.');
        INSERT INTO bookings VALUES (1,1,'2026-11-10','2026-11-12','confirmed');
        """)


def recipe(schema):
    result = starter(schema)
    result.name = "Car rental expansion"
    vehicle = next(e for e in result.entities if e.table == "vehicles")
    booking = next(e for e in result.entities if e.table == "bookings")
    vehicle.target_count = 50
    vehicle.generators.update(
        {
            "name": Generator(kind="sequence", prefix="Rental vehicle "),
            "category": Generator(kind="choice", values=["compact", "van", "suv"]),
            "daily_rate": Generator(kind="number", min=60, max=250),
        }
    )
    booking.target_count = 20
    booking.generators.update(
        {
            "start_date": Generator(kind="date", start="2026-11-01", days=20),
            "end_date": Generator(kind="date", start="2026-11-02", days=30),
            "status": Generator(kind="choice", values=["confirmed", "cancelled"]),
        }
    )
    result.rules.extend(
        [
            Rule(
                id="positive-rate",
                template="range",
                table="vehicles",
                field="daily_rate",
                min=0.01,
                source="schema",
                evidence="CHECK(daily_rate > 0)",
                confirmed=True,
            ),
            Rule(
                id="booking-dates",
                template="field_order",
                table="bookings",
                field="start_date",
                other="end_date",
                source="schema",
                evidence="CHECK(end_date > start_date)",
                confirmed=True,
            ),
        ]
    )
    return result
