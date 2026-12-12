"""Agent tools for the hotel reservations environment."""

from typing import Literal

from .runtime import Environment, ToolError, tool

POLICY = """# Hotel reservations desk

You help guests of a small hotel group look up hotels, guests and bookings, and request new stays.

## Data

- Hotels have a unique name, a city and a tier of standard or signature.
- Guests have a name, a party type of solo, couple, family or business, and a loyalty level of none, silver or gold.
- A booking belongs to one guest and one hotel and lasts one to seven nights.
- A booking status is confirmed or declined.
- A confirmed stay may include a complimentary room upgrade, recorded as room_upgraded.

## Rules for the desk

- Identify the guest before requesting a stay, by guest ID or by name with a matching record.
- If several guests share a name, ask which one is meant instead of guessing.
- Request a stay only after the guest has confirmed the hotel and the number of nights.
- The hotel decides whether a request is confirmed and whether a stay is upgraded.
  Report the decision exactly as the booking record shows it.
- Never promise an upgrade or a confirmation before the request is made.
- Register a new guest only when no existing record matches, and only with the party type and loyalty level the guest states.
"""


class HotelEnvironment(Environment):
    name = "hotel"
    today = "2026-12-01"

    @tool
    def search_hotels(
        self,
        city: str | None = None,
        tier: Literal["standard", "signature"] | None = None,
    ):
        """List hotels, optionally only those in a city or of a tier.

        Args:
            city: Exact city name, such as Seattle.
            tier: Hotel tier, standard or signature.
        """
        return self.rows(
            """SELECT id, name, city, tier FROM hotels
               WHERE (:city IS NULL OR city = :city) AND (:tier IS NULL OR tier = :tier)
               ORDER BY id""",
            {"city": city, "tier": tier},
        )

    @tool
    def get_hotel(self, hotel_id: int):
        """Return one hotel by ID with its name, city and tier.

        Args:
            hotel_id: The hotel's ID.
        """
        return self.require("SELECT * FROM hotels WHERE id = ?", (hotel_id,), "Hotel")

    @tool
    def find_guests(self, name: str):
        """Find guests whose name contains the given text, ignoring case.

        Args:
            name: Part or all of the guest's name, at least two characters.
        """
        if len(name.strip()) < 2:
            raise ToolError("invalid_argument", "name must have at least two characters")
        return self.rows(
            "SELECT * FROM guests WHERE name LIKE ? ESCAPE '\\' ORDER BY id",
            ("%" + name.strip().replace("%", "\\%").replace("_", "\\_") + "%",),
            limit=20,
        )

    @tool
    def get_guest(self, guest_id: int):
        """Return one guest by ID with name, party type and loyalty level.

        Args:
            guest_id: The guest's ID.
        """
        return self.require("SELECT * FROM guests WHERE id = ?", (guest_id,), "Guest")

    @tool
    def list_bookings(self, guest_id: int | None = None, hotel_id: int | None = None):
        """List the most recent bookings of a guest or a hotel, newest first, at most 50.

        Args:
            guest_id: Only bookings of this guest.
            hotel_id: Only bookings at this hotel.
        """
        if guest_id is None and hotel_id is None:
            raise ToolError("invalid_argument", "Give a guest_id, a hotel_id or both")
        where = "(:guest IS NULL OR guest_id = :guest) AND (:hotel IS NULL OR hotel_id = :hotel)"
        params = {"guest": guest_id, "hotel": hotel_id}
        total = self.db.execute(f"SELECT count(*) FROM bookings WHERE {where}", params).fetchone()
        return {
            "total": total[0],
            "bookings": self.rows(
                f"SELECT * FROM bookings WHERE {where} ORDER BY id DESC", params, limit=50
            ),
        }

    @tool
    def get_booking(self, booking_id: int):
        """Return one booking by ID with status, nights and room_upgraded.

        Args:
            booking_id: The booking's ID.
        """
        return self.require("SELECT * FROM bookings WHERE id = ?", (booking_id,), "Booking")

    @tool(write=True)
    def request_booking(self, guest_id: int, hotel_id: int, nights: int):
        """Request a stay for a guest at a hotel. Returns the new booking with its status.

        Args:
            guest_id: The guest's ID.
            hotel_id: The hotel's ID.
            nights: Number of nights, from 1 to 7.
        """
        if not 1 <= nights <= 7:
            raise ToolError("invalid_argument", "nights must be between 1 and 7")
        self.require("SELECT id FROM guests WHERE id = ?", (guest_id,), "Guest")
        self.require("SELECT id FROM hotels WHERE id = ?", (hotel_id,), "Hotel")
        booking = self.decide(
            "bookings",
            {"guest_id": guest_id, "hotel_id": hotel_id, "nights": nights},
            ("status", "room_upgraded"),
        )
        cursor = self.db.execute(
            """INSERT INTO bookings (guest_id, hotel_id, nights, status, room_upgraded)
               VALUES (:guest_id, :hotel_id, :nights, :status, :room_upgraded)""",
            booking,
        )
        return self.require("SELECT * FROM bookings WHERE id = ?", (cursor.lastrowid,), "Booking")

    @tool(write=True)
    def register_guest(
        self,
        name: str,
        party_type: Literal["solo", "couple", "family", "business"],
        loyalty: Literal["none", "silver", "gold"] = "none",
    ):
        """Register a new guest and return the record with its new ID.

        Args:
            name: The guest's full name.
            party_type: Who usually travels: solo, couple, family or business.
            loyalty: Loyalty level the guest already holds, none if not a member.
        """
        if len(name.split()) < 2:
            raise ToolError("invalid_argument", "name must include a first and last name")
        cursor = self.db.execute(
            "INSERT INTO guests (name, party_type, loyalty) VALUES (?, ?, ?)",
            (" ".join(name.split()), party_type, loyalty),
        )
        return self.require("SELECT * FROM guests WHERE id = ?", (cursor.lastrowid,), "Guest")
