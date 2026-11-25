BEGIN TRANSACTION;
CREATE TABLE hotels (
          id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, city TEXT NOT NULL,
          tier TEXT NOT NULL CHECK(tier IN ('standard','signature'))
        );
INSERT INTO "hotels" VALUES(1,'Harbor Inn','Seattle','standard');
INSERT INTO "hotels" VALUES(2,'The Alder','Seattle','signature');
INSERT INTO "hotels" VALUES(3,'Peachtree Lodge','Atlanta','standard');
INSERT INTO "hotels" VALUES(4,'Lakeshore House','Chicago','signature');
INSERT INTO "hotels" VALUES(5,'Bayfront Suites','Miami','standard');
INSERT INTO "hotels" VALUES(6,'Mission Court','Austin','standard');
CREATE TABLE guests (
          id INTEGER PRIMARY KEY, name TEXT NOT NULL,
          party_type TEXT NOT NULL CHECK(party_type IN ('solo','couple','family','business')),
          loyalty TEXT NOT NULL CHECK(loyalty IN ('none','silver','gold'))
        );
INSERT INTO "guests" VALUES(1,'Maya Chen','couple','silver');
INSERT INTO "guests" VALUES(2,'Luis Ortega','business','gold');
INSERT INTO "guests" VALUES(3,'Priya Nair','family','none');
INSERT INTO "guests" VALUES(4,'Sam Walker','solo','none');
INSERT INTO "guests" VALUES(5,'Ava Brooks','couple','none');
INSERT INTO "guests" VALUES(6,'Noah Kim','business','silver');
INSERT INTO "guests" VALUES(7,'Grace Lee','family','gold');
INSERT INTO "guests" VALUES(8,'Omar Haddad','solo','silver');
INSERT INTO "guests" VALUES(9,'Elena Rossi','couple','gold');
INSERT INTO "guests" VALUES(10,'Jamal Price','solo','none');
INSERT INTO "guests" VALUES(11,'Hana Sato','family','silver');
INSERT INTO "guests" VALUES(12,'Ben Foster','business','none');
CREATE TABLE bookings (
          id INTEGER PRIMARY KEY, guest_id INTEGER NOT NULL REFERENCES guests(id),
          hotel_id INTEGER NOT NULL REFERENCES hotels(id),
          nights INTEGER NOT NULL CHECK(nights BETWEEN 1 AND 7),
          status TEXT NOT NULL CHECK(status IN ('confirmed','declined')),
          room_upgraded INTEGER NOT NULL CHECK(room_upgraded IN (0,1))
        );
INSERT INTO "bookings" VALUES(1,1,1,2,'confirmed',0);
INSERT INTO "bookings" VALUES(2,2,2,3,'confirmed',1);
INSERT INTO "bookings" VALUES(3,3,3,4,'confirmed',0);
INSERT INTO "bookings" VALUES(4,4,5,1,'confirmed',0);
INSERT INTO "bookings" VALUES(5,5,6,2,'confirmed',1);
INSERT INTO "bookings" VALUES(6,6,4,2,'confirmed',0);
INSERT INTO "bookings" VALUES(7,7,2,5,'confirmed',0);
INSERT INTO "bookings" VALUES(8,8,1,1,'confirmed',0);
INSERT INTO "bookings" VALUES(9,9,4,3,'confirmed',0);
INSERT INTO "bookings" VALUES(10,10,3,2,'confirmed',0);
INSERT INTO "bookings" VALUES(11,11,5,6,'confirmed',1);
INSERT INTO "bookings" VALUES(12,12,6,1,'confirmed',0);
INSERT INTO "bookings" VALUES(13,1,3,2,'confirmed',0);
INSERT INTO "bookings" VALUES(14,2,4,2,'confirmed',0);
INSERT INTO "bookings" VALUES(15,7,5,4,'confirmed',0);
INSERT INTO "bookings" VALUES(16,8,6,3,'confirmed',0);
COMMIT;
