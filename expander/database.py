"""Read-only inspection and safe identifiers for imported SQLite databases."""

import sqlite3
from contextlib import contextmanager
from pathlib import Path


def quote(name):
    return '"' + name.replace('"', '""') + '"'


@contextmanager
def connect(path, readonly=False):
    db = sqlite3.connect(
        Path(path).resolve().as_uri() + ("?mode=ro" if readonly else "?mode=rw"), uri=True
    )
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA trusted_schema=OFF")
    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 10_000_000)
    try:
        with db:
            yield db
    finally:
        db.close()


def inspect(path):
    with connect(path, True) as db:
        tables = []
        for row in db.execute(
            "SELECT name, sql FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ):
            name = row["name"]
            columns = [dict(c) for c in db.execute(f"PRAGMA table_xinfo({quote(name)})")]
            unique_columns = set()
            for index in db.execute(f"PRAGMA index_list({quote(name)})"):
                if index["unique"]:
                    fields = list(db.execute(f"PRAGMA index_info({quote(index['name'])})"))
                    if len(fields) == 1 and fields[0]["name"]:
                        unique_columns.add(fields[0]["name"])
            for column in columns:
                column["unique"] = column["name"] in unique_columns
                column["non_null_count"] = db.execute(
                    f"SELECT count({quote(column['name'])}) FROM {quote(name)}"
                ).fetchone()[0]
            foreign_keys = [dict(f) for f in db.execute(f"PRAGMA foreign_key_list({quote(name)})")]
            for foreign_key in foreign_keys:
                if foreign_key["to"] is None:
                    parent_keys = sorted(
                        (
                            dict(c)
                            for c in db.execute(f"PRAGMA table_info({quote(foreign_key['table'])})")
                            if c["pk"]
                        ),
                        key=lambda c: c["pk"],
                    )
                    if foreign_key["seq"] < len(parent_keys):
                        foreign_key["to"] = parent_keys[foreign_key["seq"]]["name"]
            tables.append(
                {
                    "name": name,
                    "sql": row["sql"],
                    "columns": columns,
                    "foreign_keys": foreign_keys,
                    "count": db.execute(f"SELECT count(*) FROM {quote(name)}").fetchone()[0],
                    "samples": [
                        dict(r) for r in db.execute(f"SELECT * FROM {quote(name)} LIMIT 5")
                    ],
                }
            )
        if not tables:
            raise ValueError("Database contains no tables")
        for table in tables:
            for row in table["samples"]:
                if any(isinstance(v, bytes) for v in row.values()):
                    raise ValueError("BLOB fields are not supported in this version")
        return {
            "tables": tables,
            "constraints": "SQLite NOT NULL, UNIQUE, CHECK, and foreign keys remain enforced. Generated columns and triggers are preserved.",
        }


def backup(source, destination):
    with connect(source, True) as src, sqlite3.connect(destination) as dst:
        src.backup(dst)
