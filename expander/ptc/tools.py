"""Real SQLite tools with half-open booking intervals and atomic reservations."""

from datetime import date

from ..database import connect


def rental_days(start_date, end_date):
    start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
    if start.isoformat() != start_date or end.isoformat() != end_date or end <= start:
        raise ValueError("Use ISO dates with end_date after start_date")
    return (end - start).days


class RentalTools:
    def __init__(self, path):
        self.path = path
        self.trace = []

    def search_vehicles(self, category, max_daily_rate, start_date, end_date):
        rental_days(start_date, end_date)
        with connect(self.path, True) as db:
            return [
                dict(row)
                for row in db.execute(
                    """SELECT id, name, category, daily_rate FROM vehicles v
                    WHERE category=? AND daily_rate<=? AND NOT EXISTS (
                      SELECT 1 FROM bookings b WHERE b.vehicle_id=v.id
                      AND b.status='confirmed' AND b.start_date<? AND b.end_date>?)
                    ORDER BY daily_rate, id""",
                    (category, max_daily_rate, end_date, start_date),
                )
            ]

    def quote_rental(self, vehicle_id, start_date, end_date):
        days = rental_days(start_date, end_date)
        with connect(self.path, True) as db:
            row = db.execute("SELECT daily_rate FROM vehicles WHERE id=?", (vehicle_id,)).fetchone()
            if row is None:
                raise ValueError("Unknown vehicle")
            return {"vehicle_id": vehicle_id, "days": days, "total": round(days * row[0], 2)}

    def book_vehicle(self, vehicle_id, start_date, end_date):
        rental_days(start_date, end_date)
        with connect(self.path) as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM vehicles WHERE id=?", (vehicle_id,)).fetchone():
                raise ValueError("Unknown vehicle")
            if db.execute(
                """SELECT 1 FROM bookings WHERE vehicle_id=? AND status='confirmed'
                AND start_date<? AND end_date>?""",
                (vehicle_id, end_date, start_date),
            ).fetchone():
                raise ValueError("Vehicle is unavailable for these dates")
            cursor = db.execute(
                """INSERT INTO bookings(vehicle_id,start_date,end_date,status)
                VALUES(?,?,?,'confirmed')""",
                (vehicle_id, start_date, end_date),
            )
            return {"id": cursor.lastrowid, "vehicle_id": vehicle_id, "status": "confirmed"}

    def call(self, name, arguments):
        if name not in {"search_vehicles", "quote_rental", "book_vehicle"}:
            raise ValueError(f"Unknown tool: {name}")
        result = getattr(self, name)(**arguments)
        self.trace.append({"tool": name, "arguments": arguments, "result": result})
        return result


TOOL_DOCS = """search_vehicles(category, max_daily_rate, start_date, end_date):
  Returns all available vehicles of that category at or below the daily budget,
  sorted by daily_rate then id. Each has id, name, category, daily_rate.
quote_rental(vehicle_id, start_date, end_date): returns vehicle_id, days, total.
  Price is daily_rate times rental days, without taxes or fees.
book_vehicle(vehicle_id, start_date, end_date): atomically books an available vehicle.
  Returns id (booking ID), vehicle_id, status. Rejects overlapping confirmed bookings.
Dates are YYYY-MM-DD. Pickup is inclusive; return is exclusive.
"""
