"""Agent tools for the Chinook digital music store environment."""

from .runtime import Environment, ToolError, tool

POLICY = """# Chinook music store support

You help customers of an online music store find music, buy tracks and keep their accounts up to date.

## Data

- The catalog has artists, albums and tracks.
  Each track has a genre, a media type, a length and a price.
- Customers have contact details and an assigned support agent from the store's staff.
- An invoice records one purchase: its date, its billing address and one line per track.
  The invoice total is the sum of its lines.
- Playlists are curated by the store and list catalog tracks.

## Rules for support

- Identify the customer by customer ID or by the email address on file before looking at or changing an account.
- Never reveal one customer's details to another.
- Purchases are digital and final.
  A customer cannot buy a track they already own, and one purchase holds at most 20 tracks.
- Confirm the exact tracks with the customer before purchasing, and report the invoice total afterwards.
- Change contact details only as the customer asks.
- Register a new customer only when no account exists for their email address.
  The store assigns the support agent; tell the customer who it is.
"""

TRACK = """
    SELECT t.TrackId, t.Name, t.AlbumId, al.Title AS Album, ar.Name AS Artist, g.Name AS Genre,
           m.Name AS MediaType, t.Composer, t.Milliseconds, t.UnitPrice
    FROM Track t
    LEFT JOIN Album al ON al.AlbumId = t.AlbumId
    LEFT JOIN Artist ar ON ar.ArtistId = al.ArtistId
    LEFT JOIN Genre g ON g.GenreId = t.GenreId
    LEFT JOIN MediaType m ON m.MediaTypeId = t.MediaTypeId
"""


def like(text):
    """A LIKE pattern matching ``text`` anywhere, with wildcards escaped."""
    return "%" + text.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


class ChinookEnvironment(Environment):
    name = "chinook"
    today = "2026-01-05 00:00:00"

    @tool
    def search_tracks(
        self,
        name: str | None = None,
        artist: str | None = None,
        album: str | None = None,
        genre: str | None = None,
    ):
        """Search the catalog. Text filters match anywhere in the name, ignoring case.

        Args:
            name: Part of the track name.
            artist: Part of the artist name.
            album: Part of the album title.
            genre: Exact genre name, such as Rock or Jazz.
        """
        if not any((name, artist, album, genre)):
            raise ToolError("invalid_argument", "Give at least one filter")
        where, params = [], []
        for column, value in (("t.Name", name), ("ar.Name", artist), ("al.Title", album)):
            if value:
                where.append(f"{column} LIKE ? ESCAPE '\\'")
                params.append(like(value))
        if genre:
            where.append("g.Name = ?")
            params.append(genre)
        sql = f"{TRACK} WHERE {' AND '.join(where)} ORDER BY t.TrackId"
        total = self.db.execute(f"SELECT count(*) FROM ({sql})", params).fetchone()[0]
        return {"total": total, "tracks": self.rows(sql, params, limit=25)}

    @tool
    def get_track(self, track_id: int):
        """Return one track with its album, artist, genre, media type and price.

        Args:
            track_id: The track's ID.
        """
        return self.require(f"{TRACK} WHERE t.TrackId = ?", (track_id,), "Track")

    @tool
    def get_album(self, album_id: int):
        """Return one album with its artist and its tracks in order.

        Args:
            album_id: The album's ID.
        """
        album = self.require(
            """SELECT al.AlbumId, al.Title, ar.ArtistId, ar.Name AS Artist FROM Album al
               LEFT JOIN Artist ar ON ar.ArtistId = al.ArtistId WHERE al.AlbumId = ?""",
            (album_id,),
            "Album",
        )
        album["tracks"] = self.rows(
            f"{TRACK} WHERE t.AlbumId = ? ORDER BY t.TrackId", (album_id,), limit=100
        )
        return album

    @tool
    def list_genres(self):
        """List every genre name in the catalog."""
        return [r["Name"] for r in self.rows("SELECT Name FROM Genre ORDER BY Name", limit=100)]

    @tool
    def find_customers(self, email: str | None = None, last_name: str | None = None):
        """Find customers by exact email address or by part of the last name.

        Args:
            email: The customer's email address, matched exactly, ignoring case.
            last_name: Part of the customer's last name.
        """
        if not email and not last_name:
            raise ToolError("invalid_argument", "Give an email or a last name")
        if email:
            return self.rows(
                "SELECT CustomerId, FirstName, LastName, Email, Country FROM Customer "
                "WHERE lower(Email) = lower(?) ORDER BY CustomerId",
                (email.strip(),),
            )
        return self.rows(
            "SELECT CustomerId, FirstName, LastName, Email, Country FROM Customer "
            "WHERE LastName LIKE ? ESCAPE '\\' ORDER BY CustomerId",
            (like(last_name),),
            limit=20,
        )

    @tool
    def get_customer(self, customer_id: int):
        """Return a customer's account, with the name and email of their support agent.

        Args:
            customer_id: The customer's ID.
        """
        customer = self.require(
            "SELECT * FROM Customer WHERE CustomerId = ?", (customer_id,), "Customer"
        )
        rep = self.row(
            "SELECT EmployeeId, FirstName, LastName, Email FROM Employee WHERE EmployeeId = ?",
            (customer["SupportRepId"],),
        )
        customer["SupportRep"] = rep
        return customer

    @tool
    def list_invoices(self, customer_id: int):
        """List a customer's invoices, newest first, at most 50.

        Args:
            customer_id: The customer's ID.
        """
        self.require("SELECT 1 FROM Customer WHERE CustomerId = ?", (customer_id,), "Customer")
        return self.rows(
            """SELECT InvoiceId, InvoiceDate, Total,
                      (SELECT count(*) FROM InvoiceLine l WHERE l.InvoiceId = i.InvoiceId) AS Lines
               FROM Invoice i WHERE CustomerId = ? ORDER BY InvoiceDate DESC, InvoiceId DESC""",
            (customer_id,),
        )

    @tool
    def get_invoice(self, invoice_id: int):
        """Return one invoice with its billing address and every line.

        Args:
            invoice_id: The invoice's ID.
        """
        invoice = self.require(
            "SELECT * FROM Invoice WHERE InvoiceId = ?", (invoice_id,), "Invoice"
        )
        invoice["lines"] = self.rows(
            """SELECT l.InvoiceLineId, l.TrackId, t.Name, l.UnitPrice, l.Quantity
               FROM InvoiceLine l JOIN Track t ON t.TrackId = l.TrackId
               WHERE l.InvoiceId = ? ORDER BY l.InvoiceLineId""",
            (invoice_id,),
            limit=100,
        )
        return invoice

    @tool
    def owned_tracks(self, customer_id: int, track_ids: list[int]):
        """Say which of the given tracks the customer has already bought.

        Args:
            customer_id: The customer's ID.
            track_ids: Track IDs to check, at most 50.
        """
        if not 1 <= len(track_ids) <= 50:
            raise ToolError("invalid_argument", "Give between 1 and 50 track IDs")
        self.require("SELECT 1 FROM Customer WHERE CustomerId = ?", (customer_id,), "Customer")
        marks = ",".join("?" * len(track_ids))
        owned = {
            r["TrackId"]
            for r in self.rows(
                f"""SELECT DISTINCT l.TrackId FROM InvoiceLine l
                    JOIN Invoice i ON i.InvoiceId = l.InvoiceId
                    WHERE i.CustomerId = ? AND l.TrackId IN ({marks})""",
                (customer_id, *track_ids),
                limit=50,
            )
        }
        return {str(t): t in owned for t in track_ids}

    @tool(write=True)
    def purchase_tracks(self, customer_id: int, track_ids: list[int]):
        """Buy tracks for a customer at catalog prices and return the new invoice.

        Args:
            customer_id: The customer's ID.
            track_ids: Distinct track IDs to buy, from 1 to 20.
        """
        if not 1 <= len(track_ids) <= 20 or len(set(track_ids)) != len(track_ids):
            raise ToolError("invalid_argument", "Give 1 to 20 distinct track IDs")
        customer = self.require(
            "SELECT * FROM Customer WHERE CustomerId = ?", (customer_id,), "Customer"
        )
        prices = {}
        for track_id in track_ids:
            track = self.require(
                "SELECT UnitPrice FROM Track WHERE TrackId = ?", (track_id,), f"Track {track_id}"
            )
            prices[track_id] = track["UnitPrice"]
        owned = [t for t, mine in self.owned_tracks(customer_id, track_ids).items() if mine]
        if owned:
            raise ToolError("already_owned", f"The customer already owns tracks {owned}")
        invoice_id = self.db.execute("SELECT coalesce(max(InvoiceId), 0) + 1 FROM Invoice")
        invoice_id = invoice_id.fetchone()[0]
        total = round(sum(prices.values()), 2)
        self.db.execute(
            """INSERT INTO Invoice (InvoiceId, CustomerId, InvoiceDate, BillingAddress,
                   BillingCity, BillingState, BillingCountry, BillingPostalCode, Total)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                invoice_id,
                customer_id,
                self.today,
                customer["Address"],
                customer["City"],
                customer["State"],
                customer["Country"],
                customer["PostalCode"],
                total,
            ),
        )
        line_id = self.db.execute("SELECT coalesce(max(InvoiceLineId), 0) FROM InvoiceLine")
        line_id = line_id.fetchone()[0]
        for offset, track_id in enumerate(track_ids, start=1):
            self.db.execute(
                "INSERT INTO InvoiceLine (InvoiceLineId, InvoiceId, TrackId, UnitPrice, Quantity) "
                "VALUES (?, ?, ?, ?, 1)",
                (line_id + offset, invoice_id, track_id, prices[track_id]),
            )
        return self.get_invoice(invoice_id)

    @tool(write=True)
    def update_customer_contact(
        self,
        customer_id: int,
        email: str | None = None,
        phone: str | None = None,
        address: str | None = None,
        city: str | None = None,
        state: str | None = None,
        country: str | None = None,
        postal_code: str | None = None,
    ):
        """Change a customer's contact details. Fields left out stay as they are.

        Args:
            customer_id: The customer's ID.
            email: New email address.
            phone: New phone number.
            address: New street address.
            city: New city.
            state: New state or province.
            country: New country.
            postal_code: New postal code.
        """
        self.require("SELECT 1 FROM Customer WHERE CustomerId = ?", (customer_id,), "Customer")
        changes = {
            column: value
            for column, value in (
                ("Email", email),
                ("Phone", phone),
                ("Address", address),
                ("City", city),
                ("State", state),
                ("Country", country),
                ("PostalCode", postal_code),
            )
            if value is not None
        }
        if not changes:
            raise ToolError("invalid_argument", "Give at least one field to change")
        if "Email" in changes:
            self.check_email(changes["Email"], customer_id)
        assignments = ", ".join(f"{column} = ?" for column in changes)
        self.db.execute(
            f"UPDATE Customer SET {assignments} WHERE CustomerId = ?",
            (*changes.values(), customer_id),
        )
        return self.get_customer(customer_id)

    def check_email(self, email, customer_id=None):
        if "@" not in email or " " in email.strip():
            raise ToolError("invalid_argument", "email is not a valid address")
        taken = self.row(
            "SELECT CustomerId FROM Customer WHERE lower(Email) = lower(?) AND CustomerId IS NOT ?",
            (email.strip(), customer_id),
        )
        if taken:
            raise ToolError("email_in_use", "Another account already uses that email address")

    @tool(write=True)
    def register_customer(
        self,
        first_name: str,
        last_name: str,
        email: str,
        country: str,
        city: str | None = None,
        state: str | None = None,
        address: str | None = None,
        postal_code: str | None = None,
        phone: str | None = None,
        company: str | None = None,
    ):
        """Create a customer account; the store assigns its support agent.

        Args:
            first_name: The customer's first name.
            last_name: The customer's last name.
            email: The customer's email address, which must not belong to another account.
            country: The customer's country, such as Brazil or USA.
            city: The customer's city.
            state: The customer's state or province.
            address: The customer's street address.
            postal_code: The customer's postal code.
            phone: The customer's phone number.
            company: The customer's company, for business accounts.
        """
        if not first_name.strip() or not last_name.strip() or not country.strip():
            raise ToolError("invalid_argument", "first_name, last_name and country are required")
        self.check_email(email)
        row = {
            "FirstName": first_name.strip(),
            "LastName": last_name.strip(),
            "Company": company,
            "Address": address,
            "City": city,
            "State": state,
            "Country": country.strip(),
            "PostalCode": postal_code,
            "Phone": phone,
            "Fax": None,
            "Email": email.strip(),
        }
        row = self.decide("Customer", row, ("SupportRepId",))
        row["CustomerId"] = self.db.execute(
            "SELECT coalesce(max(CustomerId), 0) + 1 FROM Customer"
        ).fetchone()[0]
        columns = ", ".join(row)
        self.db.execute(
            f"INSERT INTO Customer ({columns}) VALUES ({', '.join('?' * len(row))})",
            tuple(row.values()),
        )
        return self.get_customer(row["CustomerId"])

    @tool
    def list_playlists(self):
        """List the store's playlists with how many tracks each holds."""
        return self.rows(
            """SELECT p.PlaylistId, p.Name, count(pt.TrackId) AS Tracks FROM Playlist p
               LEFT JOIN PlaylistTrack pt ON pt.PlaylistId = p.PlaylistId
               GROUP BY p.PlaylistId ORDER BY p.PlaylistId""",
            limit=100,
        )

    @tool
    def get_playlist_tracks(self, playlist_id: int, genre: str | None = None):
        """List up to 50 tracks of a playlist, optionally of one genre, with the total count.

        Args:
            playlist_id: The playlist's ID.
            genre: Exact genre name to keep.
        """
        self.require("SELECT 1 FROM Playlist WHERE PlaylistId = ?", (playlist_id,), "Playlist")
        sql = f"""{TRACK} JOIN PlaylistTrack pt ON pt.TrackId = t.TrackId
                  WHERE pt.PlaylistId = ? AND (? IS NULL OR g.Name = ?) ORDER BY t.TrackId"""
        params = (playlist_id, genre, genre)
        total = self.db.execute(f"SELECT count(*) FROM ({sql})", params).fetchone()[0]
        return {"total": total, "tracks": self.rows(sql, params)}
