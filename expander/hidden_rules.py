"""Planted hidden rules: reviewed regularities in generated data that agents must discover.

A hidden rule says that among rows of one table, an effect (a field equal to a value)
occurs at a planted share when a condition holds and at a different share otherwise.
Condition clauses may follow declared foreign keys, as lookups do. Recipes plant the rule
with ``conditional`` generators. This module checks the stored result independently:

* planted: generated rows match both planted shares within a binomial tolerance;
* discoverable: across every row an agent can read (seed and generated), the effect rate
  differs between the condition and its complement in the planted direction, with a
  two-proportion z score of at least ``min_z`` and enough rows on each side;
* hidden: no sentence of agent-facing text contains every word of a declared disclosure
  phrase. Agent-facing text is the environment docs, the tool descriptions, the schema
  SQL and every stored text value.

The recipe, this audit and the build manifest are private ground truth for task authors
and checkers. They never belong in an agent's context.
"""

import json
import math
import re
from collections import Counter
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .coverage import Tolerance, allowed_deviation
from .database import quote as q

Scalar = str | int | float | None
AGENT_FILES = ("docs.md", "tools.json")


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Clause(Model):
    # Declared single-column foreign-key hops from the rule's table, as lookups use.
    via: list[str] = Field(default_factory=list, max_length=5)
    field: str = Field(min_length=1)
    equals: Scalar


class Effect(Model):
    field: str = Field(min_length=1)
    equals: Scalar


def words(text):
    """Lowercase alphanumeric words with one trailing plural s removed."""
    return {
        word[:-1] if len(word) > 3 and word.endswith("s") else word
        for word in re.findall(r"[a-z0-9]+", str(text).lower())
    }


class HiddenRule(Model):
    id: str = Field(min_length=1, max_length=100)
    statement: str = Field(min_length=1, max_length=1000)
    table: str = Field(min_length=1)
    # Rows outside this population (every clause must hold) are not measured.
    among: list[Clause] = Field(default_factory=list, max_length=5)
    when: list[Clause] = Field(min_length=1, max_length=5)
    effect: Effect
    share_when: float = Field(ge=0, le=1)
    share_otherwise: float = Field(ge=0, le=1)
    tolerance: Tolerance = Field(default_factory=Tolerance)
    min_z: float = Field(default=4.0, ge=0, le=50)
    min_support: int = Field(default=30, ge=1)
    # Phrases whose words, all in one sentence of agent-facing text, would disclose the rule.
    disclosure: list[list[str]] = Field(min_length=1, max_length=50)
    rationale: str = Field(min_length=1)
    confirmed: bool = False

    @model_validator(mode="after")
    def complete(self):
        if self.share_when == self.share_otherwise:
            raise ValueError(f"{self.id}: equal shares do not state a rule")
        for phrase in self.disclosure:
            if not phrase or any(len(words(item)) != 1 for item in phrase):
                raise ValueError(f"{self.id}: each disclosure phrase lists single words")
        keys = [(tuple(c.via), c.field) for c in self.among + self.when]
        if len(keys) != len(set(keys)):
            raise ValueError(f"{self.id}: repeated condition clause")
        if ((), self.effect.field) in keys:
            raise ValueError(f"{self.id}: the effect field cannot also be a condition")
        return self


def foreign_key_hops(db, table, via):
    """Resolve hops to (column, target table, target key), as lookup paths do."""
    from .record_generation import foreign_key_path

    return foreign_key_path(db, table, via)


def clause_table(db, rule, clause):
    hops = foreign_key_hops(db, rule.table, clause.via)
    return hops[-1][1] if hops else rule.table


def measured_rows(db, rule):
    """Yield (base row, in population, condition holds, effect holds) for every row."""
    columns = [row[1] for row in db.execute(f"PRAGMA table_xinfo({q(rule.table)})")]
    if rule.effect.field not in columns:
        raise ValueError(f"{rule.id}: {rule.table} has no column {rule.effect.field}")
    clauses = rule.among + rule.when
    joins, selects, alias_count = [], [], 0
    for clause in clauses:
        alias = "t"
        for column, target, key in foreign_key_hops(db, rule.table, clause.via):
            alias_count += 1
            nxt = f"j{alias_count}"
            joins.append(f"LEFT JOIN {q(target)} {nxt} ON {nxt}.{q(key)} = {alias}.{q(column)}")
            alias = nxt
        target_table = clause_table(db, rule, clause)
        target_columns = {row[1] for row in db.execute(f"PRAGMA table_xinfo({q(target_table)})")}
        if clause.field not in target_columns:
            raise ValueError(f"{rule.id}: {target_table} has no column {clause.field}")
        selects.append(f"{alias}.{q(clause.field)}")
    query = (
        "SELECT "
        + ", ".join([f"t.{q(c)}" for c in columns] + selects)
        + f" FROM {q(rule.table)} t "
        + " ".join(joins)
    )
    effect_index = columns.index(rule.effect.field)
    for row in db.execute(query):
        base = tuple(row[: len(columns)])
        matches = [
            same(value, clause.equals)
            for value, clause in zip(row[len(columns) :], clauses, strict=True)
        ]
        yield (
            base,
            all(matches[: len(rule.among)]),
            all(matches[len(rule.among) :]),
            same(base[effect_index], rule.effect.equals),
        )


def same(value, expected):
    if isinstance(value, bool) or isinstance(expected, bool):
        return False
    return value == expected and (value is None) == (expected is None)


def split_rows(db, seed_db, rule):
    """Measured rows split into seed rows and generated rows (the multiset difference)."""
    remaining = Counter(base for base, *_ in measured_rows(seed_db, rule))
    seed_rows, generated = [], []
    for base, included, holds, effect in measured_rows(db, rule):
        is_seed = bool(remaining[base])
        if is_seed:
            remaining[base] -= 1
        if included:
            (seed_rows if is_seed else generated).append((holds, effect))
    if +remaining:
        raise ValueError(f"{rule.id}: seed rows of {rule.table} are missing from the expansion")
    return seed_rows, generated


def instances(db, seed_db, rule, limit=20):
    """Generated rows where the condition holds, for task authors to build tasks from."""
    columns = [row[1] for row in db.execute(f"PRAGMA table_xinfo({q(rule.table)})")]
    remaining = Counter(base for base, *_ in measured_rows(seed_db, rule))
    found = []
    for base, included, holds, effect in measured_rows(db, rule):
        if remaining[base]:
            remaining[base] -= 1
        elif included and holds:
            found.append({"row": dict(zip(columns, base, strict=True)), "effect_holds": effect})
            if len(found) == limit:
                break
    return found


def share_check(rows, holds, share, tolerance):
    group = [effect for h, effect in rows if h == holds]
    n, k = len(group), sum(group)
    expected = share * n
    allowed = allowed_deviation(n, share, tolerance) if 0 < share < 1 else 0.0
    return {
        "rows": n,
        "effect_rows": k,
        "observed_share": k / n if n else None,
        "planted_share": share,
        "expected_effect_rows": round(expected, 3),
        "allowed_deviation": round(allowed, 3),
        "passed": bool(n) and abs(k - expected) <= allowed + 1e-9,
    }


def contrast(rows, direction, min_z, min_support):
    """Two-proportion z score of the effect rate, signed in the planted direction."""
    n1 = sum(1 for h, _ in rows if h)
    k1 = sum(1 for h, e in rows if h and e)
    n2 = len(rows) - n1
    k2 = sum(1 for h, e in rows if not h and e)
    z = 0.0
    if n1 and n2:
        pooled = (k1 + k2) / (n1 + n2)
        spread = math.sqrt(pooled * (1 - pooled) * (1 / n1 + 1 / n2))
        if spread:
            z = direction * (k1 / n1 - k2 / n2) / spread
    return {
        "rows_when": n1,
        "rows_otherwise": n2,
        "share_when": k1 / n1 if n1 else None,
        "share_otherwise": k2 / n2 if n2 else None,
        "z": round(z, 3),
        "min_z": min_z,
        "min_support": min_support,
        "passed": n1 >= min_support and n2 >= min_support and z >= min_z,
    }


def sentences(text):
    return [part for part in re.split(r"[.!?;\n]+", text) if part.strip()]


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


def agent_text(db, source):
    """Units of text an agent can see: docs and tool sentences, schema SQL, text values."""
    units = []
    source = Path(source) if source is not None else None
    files = []
    if source is not None:
        docs = source / "docs.md"
        if docs.exists():
            files.append("docs.md")
            units += [("docs.md", s) for s in sentences(docs.read_text())]
        tools = source / "tools.json"
        if tools.exists():
            files.append("tools.json")
            for text in strings(json.loads(tools.read_text() or "{}")):
                units += [("tools.json", s) for s in sentences(text)]
    for (sql,) in db.execute("SELECT sql FROM sqlite_schema WHERE sql IS NOT NULL"):
        units.append(("schema", sql))
    tables = [row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")]
    for table in tables:
        for column in [row[1] for row in db.execute(f"PRAGMA table_xinfo({q(table)})")]:
            for (value,) in db.execute(
                f"SELECT DISTINCT {q(column)} FROM {q(table)} WHERE typeof({q(column)}) = 'text'"
            ):
                units += [(f"{table}.{column}", s) for s in sentences(value)]
    return files, [(origin, text, words(text)) for origin, text in units]


def disclosures(rule, units):
    found = []
    for phrase in rule.disclosure:
        needed = set().union(*(words(item) for item in phrase))
        for origin, text, present in units:
            if needed <= present:
                found.append({"phrase": phrase, "source": origin, "text": text[:300]})
                break
    return found


def audit_hidden_rules(db, seed_db, rules, source=None):
    """Independent planted, discoverable and hidden checks for every hidden rule."""
    if not rules:
        return {"rules": [], "failed": [], "unconfirmed": [], "passed": True}
    files, units = agent_text(db, source)
    results = []
    for rule in rules:
        try:
            seed_rows, generated = split_rows(db, seed_db, rule)
        except ValueError as exc:
            results.append(
                {
                    "id": rule.id,
                    "confirmed": rule.confirmed,
                    "failures": [str(exc)],
                    "passed": False,
                }
            )
            continue
        planted = {
            "when": share_check(generated, True, rule.share_when, rule.tolerance),
            "otherwise": share_check(generated, False, rule.share_otherwise, rule.tolerance),
        }
        direction = 1 if rule.share_when > rule.share_otherwise else -1
        discoverable = contrast(seed_rows + generated, direction, rule.min_z, rule.min_support)
        found = disclosures(rule, units)
        failures = []
        for side, check in planted.items():
            if not check["passed"]:
                failures.append(
                    f"planted {side}: {check['effect_rows']} of {check['rows']} rows, "
                    f"expected {check['expected_effect_rows']} +/- {check['allowed_deviation']}"
                )
        if not discoverable["passed"]:
            failures.append(
                f"not discoverable: z {discoverable['z']} < {rule.min_z} or fewer than "
                f"{rule.min_support} rows on a side"
            )
        failures += [f"disclosed by {item['source']}: {item['text']!r}" for item in found]
        results.append(
            {
                "id": rule.id,
                "statement": rule.statement,
                "table": rule.table,
                "among": [clause.model_dump() for clause in rule.among],
                "when": [clause.model_dump() for clause in rule.when],
                "effect": rule.effect.model_dump(),
                "confirmed": rule.confirmed,
                "seed_rows": len(seed_rows),
                "generated_rows": len(generated),
                "planted": planted,
                "discoverable": discoverable,
                "hidden": {"agent_files": files, "disclosures": found, "passed": not found},
                "failures": failures,
                "passed": rule.confirmed and not failures,
            }
        )
    return {
        "rules": results,
        "failed": [r["id"] for r in results if not r["passed"]],
        "unconfirmed": [r["id"] for r in results if not r["confirmed"]],
        "passed": all(r["passed"] for r in results),
    }
