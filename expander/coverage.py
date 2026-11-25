"""Reviewed behavioral coverage: expected versus observed category counts.

Integrity checks prove that each generated record is valid. They cannot show that an
ordinary seed behavior survived expansion. A coverage behavior names a reviewed
feature, a population, and one of three policies:

* ``seed_frequency``: every category keeps its seed share within a binomial tolerance.
  A category that never occurs in the seed must not appear in generated records.
* ``minimum``: rare but valid cases must appear at least a stated number of times.
* ``departure``: generated shares deliberately differ from the seed. The reviewed
  shares and a rationale are required, so a departure is never silent.

Features are known extractors selected by name or declared over SQLite columns.
Recipes never supply executable code or SQL.
"""

import json
import math
from collections import Counter
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .database import quote as q


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


Category = Any


def category_key(value):
    """Stable JSON identity for scalar or tuple categories."""
    if isinstance(value, tuple):
        value = list(value)
    return json.dumps(value, sort_keys=True)


class Tolerance(Model):
    # Allowed count deviation is max(absolute * n, z * sqrt(n * p * (1 - p))).
    z: float = Field(default=4.0, ge=0, le=10)
    absolute: float = Field(default=0.0, ge=0, le=1)


class FieldsFeature(Model):
    kind: Literal["fields"]
    table: str
    fields: list[str] = Field(min_length=1)


class ChildCountFeature(Model):
    kind: Literal["child_count"]
    relationship: str
    maximum_bucket: int | None = Field(default=None, ge=0)


class MatchesFeature(Model):
    """Whether row fields equal the fields of the row they reference."""

    kind: Literal["matches"]
    table: str
    target_table: str
    join: dict[str, str] = Field(min_length=1)
    compare: dict[str, str] = Field(min_length=1)


SqliteFeature = Annotated[
    FieldsFeature | ChildCountFeature | MatchesFeature, Field(discriminator="kind")
]


class Minimum(Model):
    category: Category
    count: int = Field(ge=1)


class Share(Model):
    category: Category
    share: float = Field(ge=0, le=1)


class Behavior(Model):
    id: str = Field(min_length=1, max_length=100)
    description: str = Field(min_length=1)
    feature: str | SqliteFeature
    policy: Literal["seed_frequency", "minimum", "departure"]
    evidence: str = Field(min_length=1)
    confirmed: bool = False
    tolerance: Tolerance = Field(default_factory=Tolerance)
    minimums: list[Minimum] = Field(default_factory=list)
    shares: list[Share] = Field(default_factory=list)
    rationale: str = ""

    @model_validator(mode="after")
    def complete(self):
        if self.policy == "minimum" and not self.minimums:
            raise ValueError(f"{self.id}: a minimum policy needs minimum counts")
        if self.policy != "minimum" and self.minimums:
            raise ValueError(f"{self.id}: minimum counts require the minimum policy")
        if self.policy == "departure":
            if not self.shares or not self.rationale.strip():
                raise ValueError(f"{self.id}: a departure needs reviewed shares and a rationale")
            if abs(sum(s.share for s in self.shares) - 1) > 1e-9:
                raise ValueError(f"{self.id}: departure shares must sum to one")
        elif self.shares:
            raise ValueError(f"{self.id}: explicit shares require the departure policy")
        keys = [category_key(item.category) for item in self.minimums + self.shares]
        if len(keys) != len(set(keys)):
            raise ValueError(f"{self.id}: repeated category")
        return self


class SqliteBehavior(Behavior):
    """SQLite recipes declare column-based features rather than named extractors."""

    feature: SqliteFeature


def allowed_deviation(n, share, tolerance):
    return max(tolerance.absolute * n, tolerance.z * math.sqrt(n * share * (1 - share)))


def evaluate(behavior, seed_values, generated_values):
    """Compare category counts. ``None`` excludes a record from the population."""
    seed = Counter(category_key(v) for v in seed_values if v is not None)
    generated = Counter(category_key(v) for v in generated_values if v is not None)
    n_seed, n_generated = sum(seed.values()), sum(generated.values())
    rows, failures = [], []
    if behavior.policy == "minimum":
        expected = {category_key(m.category): m.count for m in behavior.minimums}
        for key, minimum in expected.items():
            observed = generated[key]
            passed = observed >= minimum
            rows.append(
                {
                    "category": json.loads(key),
                    "seed_count": seed[key],
                    "minimum_count": minimum,
                    "observed_count": observed,
                    "passed": passed,
                }
            )
            if not passed:
                failures.append(f"{json.loads(key)}: {observed} < minimum {minimum}")
    else:
        if behavior.policy == "departure":
            shares = {category_key(s.category): s.share for s in behavior.shares}
        else:
            shares = {key: count / n_seed for key, count in seed.items()} if n_seed else {}
        if behavior.policy == "seed_frequency" and not n_seed:
            failures.append("seed population is empty")
        for key in sorted(shares.keys() | generated.keys()):
            share = shares.get(key, 0.0)
            expected_count = share * n_generated
            observed = generated[key]
            allowed = allowed_deviation(n_generated, share, behavior.tolerance) if share else 0.0
            passed = abs(observed - expected_count) <= allowed + 1e-9
            rows.append(
                {
                    "category": json.loads(key),
                    "seed_count": seed[key],
                    "seed_share": seed[key] / n_seed if n_seed else None,
                    "expected_share": share,
                    "expected_count": round(expected_count, 3),
                    "observed_count": observed,
                    "observed_share": observed / n_generated if n_generated else None,
                    "allowed_deviation": round(allowed, 3),
                    "passed": passed,
                }
            )
            if not passed:
                label = json.loads(key)
                if not share:
                    failures.append(
                        f"{label}: {observed} generated, absent from the reviewed expectation"
                    )
                else:
                    failures.append(
                        f"{label}: expected {expected_count:.1f} +/- {allowed:.1f}, observed {observed}"
                    )
    if not n_generated:
        failures.append("generated population is empty")
    return {
        "id": behavior.id,
        "description": behavior.description,
        "policy": behavior.policy,
        "feature": behavior.feature
        if isinstance(behavior.feature, str)
        else behavior.feature.model_dump(),
        "evidence": behavior.evidence,
        "rationale": behavior.rationale,
        "confirmed": behavior.confirmed,
        "tolerance": behavior.tolerance.model_dump(),
        "seed_population": n_seed,
        "generated_population": n_generated,
        "categories": rows,
        "failures": failures,
        "passed": behavior.confirmed and not failures,
    }


def summarize(results):
    unconfirmed = [r["id"] for r in results if not r["confirmed"]]
    return {
        "behaviors": results,
        "unconfirmed": unconfirmed,
        "failed": [r["id"] for r in results if not r["passed"]],
        "passed": all(r["passed"] for r in results),
    }


# SQLite features. Generated rows are those beyond the seed's multiset of rows.


def _added(db, seed_db, table, fields):
    columns = ", ".join(q(name) for name in fields)
    seed = Counter(tuple(row) for row in seed_db.execute(f"SELECT {columns} FROM {q(table)}"))
    final = Counter(tuple(row) for row in db.execute(f"SELECT {columns} FROM {q(table)}"))
    if seed - final:
        raise ValueError(f"coverage: seed rows of {table} are missing from the expansion")
    return list(seed.elements()), list((final - seed).elements())


def _table_columns(db, table):
    return [row[1] for row in db.execute(f"PRAGMA table_xinfo({q(table)})")]


def sqlite_values(db, seed_db, feature, owned):
    if feature.kind == "fields":
        columns = _table_columns(db, feature.table)
        seed, generated = _added(db, seed_db, feature.table, columns)
        index = [columns.index(name) for name in feature.fields]

        def pick(row):
            values = tuple(row[i] for i in index)
            return values[0] if len(values) == 1 else values

        return [pick(r) for r in seed], [pick(r) for r in generated]
    if feature.kind == "matches":
        columns = _table_columns(db, feature.table)
        seed, generated = _added(db, seed_db, feature.table, columns)
        join = list(feature.join.items())
        compare = list(feature.compare.items())
        target = list(dict.fromkeys([t for _, t in join] + [t for _, t in compare]))
        query = (
            f"SELECT {', '.join(map(q, target))} FROM {q(feature.target_table)} WHERE "
            + " AND ".join(f"{q(t)} = ?" for _, t in join)
        )

        def value(source_db, row):
            record = dict(zip(columns, row, strict=True))
            found = source_db.execute(query, [record[s] for s, _ in join]).fetchall()
            if len(found) != 1:
                return None
            other = dict(zip(target, found[0], strict=True))
            return all(record[s] == other[t] for s, t in compare)

        return [value(seed_db, r) for r in seed], [value(db, r) for r in generated]
    rule = owned.get(feature.relationship)
    if rule is None:
        raise ValueError(f"coverage: unknown owned relationship {feature.relationship}")
    from .relational import owned_snapshot

    seed_records, _ = owned_snapshot(seed_db, rule)
    final, _ = owned_snapshot(db, rule)

    def bucket(n):
        cap = feature.maximum_bucket
        return n if cap is None or n < cap else f">={cap}"

    return (
        [bucket(len(r.children)) for r in seed_records.values()],
        [bucket(len(r.children)) for k, r in final.items() if k not in seed_records],
    )


def sqlite_coverage(db, seed_db, recipe):
    owned = {rule.id: rule for rule in recipe.owned_children}
    results = []
    for behavior in recipe.coverage:
        try:
            seed, generated = sqlite_values(db, seed_db, behavior.feature, owned)
        except ValueError as exc:
            # An edited seed makes the generated population undefined; fail, do not guess.
            results.append(
                {
                    "id": behavior.id,
                    "description": behavior.description,
                    "policy": behavior.policy,
                    "confirmed": behavior.confirmed,
                    "categories": [],
                    "failures": [str(exc)],
                    "passed": False,
                }
            )
            continue
        results.append(evaluate(behavior, seed, generated))
    return summarize(results)
