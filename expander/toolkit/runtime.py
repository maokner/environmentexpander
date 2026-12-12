"""Callable agent tools over a SQLite environment.

This module uses only the Python standard library, because it is copied verbatim into every
published environment package. A domain subclasses ``Environment`` and marks its tool methods
with ``@tool``. Each method's signature and docstring become a JSON function schema, and
``call`` checks arguments against that schema before running the method.

Every episode works on a private in-memory copy of the published database, so the file on
disk never changes. A tool that fails raises ``ToolError``. Its changes are rolled back and
the caller gets a structured error instead of an exception.

Write tools that create records draw the fields the business decides, such as whether a
booking is confirmed, from ``outcomes.json``. That file holds the same reviewed conditional
choices that generated the data, so new records follow the patterns of the old ones. It
belongs to the ground truth and must stay outside the agent's sandbox.
"""

import hashlib
import inspect
import json
import random
import re
import sqlite3
import types
import typing
from pathlib import Path

__all__ = ["Environment", "ToolError", "tool"]

MAX_RESULT_ROWS = 50


class ToolError(Exception):
    """A tool call the environment refuses, with a stable code for the caller."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def tool(function=None, *, write=False):
    """Mark a method as an agent tool; ``write=True`` for tools that change the database."""

    def mark(method):
        method.__tool__ = {"write": write}
        return method

    return mark(function) if function is not None else mark


def json_type(annotation):
    """JSON schema for a supported Python annotation."""
    origin, args = typing.get_origin(annotation), typing.get_args(annotation)
    if origin in (typing.Union, types.UnionType):
        options = [a for a in args if a is not type(None)]
        if len(options) != 1:
            raise TypeError(f"Unsupported union {annotation}")
        return json_type(options[0])
    if origin is typing.Literal:
        kinds = {type(a) for a in args}
        schema = json_type(kinds.pop()) if len(kinds) == 1 else {}
        return schema | {"enum": list(args)}
    if origin is list:
        return {"type": "array", "items": json_type(args[0])}
    if typing.is_typeddict(annotation):
        hints = typing.get_type_hints(annotation)
        return {
            "type": "object",
            "properties": {name: json_type(hint) for name, hint in hints.items()},
            "required": sorted(annotation.__required_keys__),
            "additionalProperties": False,
        }
    simple = {int: "integer", str: "string", float: "number", bool: "boolean"}
    if annotation in simple:
        return {"type": simple[annotation]}
    raise TypeError(f"Unsupported annotation {annotation}")


def parse_docstring(text):
    """Description and per-argument help from a Google-style docstring."""
    text = inspect.cleandoc(text or "")
    head, _, rest = text.partition("\nArgs:\n")
    arguments, current = {}, None
    for line in rest.splitlines():
        match = re.match(r"\s{4}(\w+):\s*(.*)", line)
        if match:
            current = match.group(1)
            arguments[current] = match.group(2).strip()
        elif current and line.strip():
            arguments[current] += " " + line.strip()
    return " ".join(head.split()), arguments


def check_value(value, schema, path):
    """Raise ToolError unless ``value`` fits ``schema``."""
    kind = schema.get("type")
    valid = {
        "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
        "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
        "string": lambda v: isinstance(v, str),
        "boolean": lambda v: isinstance(v, bool),
        "array": lambda v: isinstance(v, list),
        "object": lambda v: isinstance(v, dict),
        None: lambda v: True,
    }[kind]
    if not valid(value):
        raise ToolError("invalid_argument", f"{path} must be a {kind}")
    if "enum" in schema and value not in schema["enum"]:
        raise ToolError("invalid_argument", f"{path} must be one of {schema['enum']}")
    if kind == "array":
        for index, item in enumerate(value):
            check_value(item, schema["items"], f"{path}[{index}]")
    if kind == "object":
        unknown = set(value) - set(schema["properties"])
        missing = set(schema["required"]) - set(value)
        if unknown or missing:
            raise ToolError(
                "invalid_argument",
                f"{path} has unknown fields {sorted(unknown)} or misses {sorted(missing)}",
            )
        for name, item in value.items():
            check_value(item, schema["properties"][name], f"{path}.{name}")


def same(value, expected):
    """Equality as the generator's conditional cases test it."""
    if isinstance(value, bool) or isinstance(expected, bool):
        return False
    return value == expected and (value is None) == (expected is None)


class Environment:
    """Base class for a SQLite environment with agent tools."""

    #: Short domain name, such as "hotel".
    name = ""
    #: The environment's current date, which new records use.
    today = "2026-01-01"

    def __init__(self, database, outcomes=None, seed=0):
        self.source = Path(database)
        if not self.source.is_file():
            raise FileNotFoundError(self.source)
        self.outcomes = json.loads(Path(outcomes).read_text()) if outcomes else None
        self.db = None
        self.reset(seed)

    # -- episode lifecycle ---------------------------------------------------------------

    def reset(self, seed=0):
        """Start a new episode on a fresh copy of the published database."""
        if self.db is not None:
            self.db.close()
        # Autocommit mode, so each tool call's savepoint is the only transaction.
        self.db = sqlite3.connect(":memory:", isolation_level=None)
        source = sqlite3.connect(f"file:{self.source}?mode=ro", uri=True)
        try:
            source.backup(self.db)
        finally:
            source.close()
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.seed = seed
        self.calls = []

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def digest(self):
        """SHA-256 of the current database contents, to compare episode end states."""
        digest = hashlib.sha256()
        for line in self.db.iterdump():
            digest.update(line.encode())
        return digest.hexdigest()

    def save(self, path):
        """Write the current database to ``path``."""
        target = sqlite3.connect(path)
        try:
            self.db.backup(target)
        finally:
            target.close()

    # -- tool schemas and dispatch --------------------------------------------------------

    @classmethod
    def tool_methods(cls):
        return {
            name: member
            for name, member in inspect.getmembers(cls, inspect.isfunction)
            if hasattr(member, "__tool__")
        }

    @classmethod
    def tool_schema(cls, name):
        method = cls.tool_methods()[name]
        description, help_text = parse_docstring(method.__doc__)
        hints = typing.get_type_hints(method, include_extras=False)
        properties, required = {}, []
        for parameter in list(inspect.signature(method).parameters.values())[1:]:
            schema = json_type(hints[parameter.name])
            if parameter.name not in help_text:
                raise TypeError(f"{cls.__name__}.{name} does not document {parameter.name}")
            schema["description"] = help_text[parameter.name]
            properties[parameter.name] = schema
            if parameter.default is inspect.Parameter.empty:
                required.append(parameter.name)
        return {
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": {
                    "type": "object",
                    "properties": properties,
                    "required": required,
                    "additionalProperties": False,
                },
            },
        }

    @classmethod
    def tool_schemas(cls):
        """OpenAI-style function schemas for every tool, in name order."""
        return [cls.tool_schema(name) for name in sorted(cls.tool_methods())]

    def call(self, name, arguments=None):
        """Run one tool and return ``{"ok": True, "result": ...}`` or a structured error.

        Arguments are checked against the tool's schema first. A failed call leaves the
        database exactly as it was.
        """
        arguments = {} if arguments is None else arguments
        record = {"tool": name, "arguments": arguments}
        self.calls.append(record)
        try:
            if name not in self.tool_methods():
                raise ToolError("unknown_tool", f"No tool named {name!r}")
            check_value(arguments, self.tool_schema(name)["function"]["parameters"], "arguments")
            self.db.execute("SAVEPOINT tool_call")
            try:
                result = getattr(self, name)(**arguments)
            except BaseException:
                self.db.execute("ROLLBACK TO tool_call")
                self.db.execute("RELEASE tool_call")
                raise
            self.db.execute("RELEASE tool_call")
            record["ok"] = True
            return {"ok": True, "result": result}
        except ToolError as error:
            record["ok"] = False
            return {"ok": False, "error": {"code": error.code, "message": error.message}}
        except sqlite3.IntegrityError as error:
            record["ok"] = False
            return {"ok": False, "error": {"code": "constraint_failed", "message": str(error)}}

    # -- helpers for domain tools ---------------------------------------------------------

    def rows(self, sql, params=(), limit=MAX_RESULT_ROWS):
        """Run a parameterized query and return at most ``limit`` rows as dicts."""
        cursor = self.db.execute(sql, params)
        return [dict(row) for row in cursor.fetchmany(limit)]

    def row(self, sql, params=()):
        found = self.db.execute(sql, params).fetchone()
        return dict(found) if found is not None else None

    def require(self, sql, params, what):
        """The single row ``sql`` returns, or a not_found error naming ``what``."""
        found = self.row(sql, params)
        if found is None:
            raise ToolError("not_found", f"{what} not found")
        return found

    def rng(self, *parts):
        """A random generator fixed by the episode seed, the call count and ``parts``."""
        key = json.dumps([self.seed, len(self.calls), *parts], sort_keys=True, default=str)
        return random.Random(hashlib.sha256(key.encode()).hexdigest())

    def lookup(self, table, row, via, field):
        """Follow single-column foreign keys from ``row`` and read ``field`` at the end."""
        current_table, current = table, row
        for column in via:
            keys = {
                fk["from"]: fk
                for fk in map(dict, self.db.execute(f'PRAGMA foreign_key_list("{current_table}")'))
            }
            fk = keys[column]
            value = current[column]
            current_table = fk["table"]
            target = fk["to"] or self.primary_key(current_table)
            current = self.row(f'SELECT * FROM "{current_table}" WHERE "{target}" = ?', (value,))
            if current is None:
                return None
        return current[field]

    def primary_key(self, table):
        columns = [dict(c) for c in self.db.execute(f'PRAGMA table_info("{table}")')]
        return next(c["name"] for c in columns if c["pk"] == 1)

    def decide(self, table, row, fields):
        """Fill the business-decided ``fields`` of a new ``table`` row from the outcomes file.

        Fields are drawn in the order the reviewed recipe lists them, so a later choice can
        depend on an earlier one, as an upgrade depends on the booking being confirmed.
        """
        spec = (self.outcomes or {}).get("tables", {}).get(table)
        if spec is None or set(fields) - set(spec["fields"]):
            raise RuntimeError(
                f"{self.name} needs its outcomes file, with {', '.join(fields)} for {table}, to "
                "create records; pass the ground_truth/outcomes.json path when constructing "
                "the environment"
            )
        values = dict(row)
        for name, context in spec["context"].items():
            values[name] = self.lookup(table, values, context["via"], context["field"])
        rng = self.rng(table, row)
        for field, choice in spec["fields"].items():
            weights = choice["weights"]
            for case in choice["cases"]:
                if all(same(values.get(k), v) for k, v in case["when"].items()):
                    weights = case["weights"]
                    break
            values[field] = rng.choices(choice["values"], weights=weights, k=1)[0]
            row[field] = values[field]
        return row
