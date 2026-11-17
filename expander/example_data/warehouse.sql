CREATE TABLE warehouses(id INTEGER PRIMARY KEY, city TEXT NOT NULL, state TEXT NOT NULL);
CREATE TABLE shipments(
  id INTEGER PRIMARY KEY,
  warehouse_id INTEGER NOT NULL REFERENCES warehouses(id),
  quantity INTEGER NOT NULL CHECK(quantity > 0),
  unit_price REAL NOT NULL CHECK(unit_price > 0),
  total REAL NOT NULL CHECK(total > 0),
  priority TEXT NOT NULL
);
INSERT INTO warehouses VALUES(1,'Seattle','WA'),(2,'Boston','MA'),(3,'Austin','TX');
INSERT INTO shipments VALUES(1,1,2,10,20,'standard'),(2,2,1,20,20,'express');
