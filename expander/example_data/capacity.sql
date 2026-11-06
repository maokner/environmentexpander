PRAGMA foreign_keys=ON;
CREATE TABLE resources(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, capacity INTEGER NOT NULL CHECK(capacity>=0));
CREATE TABLE allocations(id INTEGER PRIMARY KEY, resource_id INTEGER NOT NULL REFERENCES resources(id), amount INTEGER NOT NULL CHECK(amount>0), status TEXT NOT NULL CHECK(status IN ('active','cancelled')));
INSERT INTO resources VALUES(1,'Workshop A',100),(2,'Workshop B',100);
INSERT INTO allocations VALUES(1,1,3,'active'),(2,2,2,'cancelled');
