BEGIN TRANSACTION;
CREATE TABLE bookings (
          id INTEGER PRIMARY KEY, vehicle_id INTEGER NOT NULL REFERENCES vehicles(id),
          start_date TEXT NOT NULL, end_date TEXT NOT NULL CHECK(end_date > start_date),
          status TEXT NOT NULL CHECK(status IN ('confirmed','cancelled'))
        );
INSERT INTO "bookings" VALUES(1,1,'2026-11-10','2026-11-12','confirmed');
CREATE TABLE vehicles (
          id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
          category TEXT NOT NULL CHECK(category IN ('compact','van','suv')),
          daily_rate REAL NOT NULL CHECK(daily_rate > 0), description TEXT
        );
INSERT INTO "vehicles" VALUES(1,'Honda Odyssey','van',190.0,'Eight seats and room for luggage.');
INSERT INTO "vehicles" VALUES(2,'Toyota Corolla','compact',85.0,'A compact car for city trips.');
INSERT INTO "vehicles" VALUES(3,'Toyota RAV4','suv',125.0,'Five seats with extra cargo space.');
COMMIT;
