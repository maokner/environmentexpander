"""Checks that generated rows look like real records and not like copies or placeholders.

Each check compares the generated rows of a grown table with its seed rows, using facts
measured from the seed (``inspect(...)["tables"][i]["profile"]``). They catch what a
reviewer spots at a glance: invented key formats, keys shared across tables, seed rows
copied whole, seed values reused, nulls dropped, copied parent fields broken, dates out of
order or piled onto a few days, and placeholder people.
"""

import math
import re
from collections import Counter

from .database import quote as q
from .fidelity import PASS_AUC, bucket, shape, two_sample
from .recipe import column_role
from .record_generation import find_in, follow, foreign_key_path
from .relational import lookup_path
from .seed_profile import parse_temporal, temporal_key
from .spec import PATTERN_CLASSES

# A table needs this many free fields before a whole-row copy means anything.
MIN_ROW_FIELDS = 4
MAX_COPIED_ROWS = 0.5
# Columns with at least this many distinct seed values, mostly unique, should not be
# filled with the seed's own values.
MIN_FREE_DISTINCT = 20
MIN_FREE_RATIO = 0.5
MAX_SEED_REUSE = 0.5
MIN_RATE_ROWS = 20
NULL_SLACK = 0.02
MAX_COPY_BREAKS = 0.001
# The classifier needs this many seed rows to say anything; categories have few values.
MIN_CLASSIFIER_ROWS = 100
# Below this many seed rows the seed's missing mass is too uncertain to judge novelty.
MIN_NOVELTY_ROWS = 30
NOVELTY_SLACK = 0.02
MAX_CATEGORIES = 30
PLACEHOLDER_PREFIX = "expanded-"
PLACEHOLDER_DOMAINS = re.compile(
    r"@(?:[^@]+\.)?(?:example\.(?:com|org|net)|test\.com|invalid|test)\Z", re.IGNORECASE
)
PLACE_ROLES = {"city", "state", "zip", "country"}
# Generators whose values the recipe states outright; their nulls and reuse are reviewed.
STATED = {"choice", "conditional", "derived", "bound", "lookup", "reference"}


def key_regex(scheme):
    if "prefix" in scheme:
        digits = rf"\d{{{scheme['width']}}}\d*" if scheme["width"] else r"\d+"
        return re.compile(re.escape(scheme["prefix"]) + digits + r"\Z")
    return re.compile(
        "".join(
            f"[{re.escape(PATTERN_CLASSES[ch])}]" if ch in PATTERN_CLASSES else re.escape(ch)
            for ch in scheme["pattern"]
        )
        + r"\Z"
    )


def from_person(entities, tables, table, field, depth=0):
    """Whether a field holds a person's own value, such as a line numbered from a contact phone.

    Person values are real-world contact data rather than system keys, so they keep their
    own formats. A lookup reads a person field, ``advance`` steps from one, and ``choose``
    picks among person values.
    """
    gen = (entities[table].generators | entities[table].context).get(field)
    if gen is None or depth > 10:
        return False
    if gen.kind == "person":
        return True
    if gen.kind == "lookup":
        target = lookup_path(tables, table, gen.via)[-1][1]
        return from_person(entities, tables, target, gen.target_field, depth + 1)
    if gen.kind == "derived" and gen.operation == "advance":
        return from_person(entities, tables, table, gen.inputs[0], depth + 1)
    if gen.kind == "derived" and gen.operation == "choose":
        return all(from_person(entities, tables, table, f, depth + 1) for f in gen.inputs[1:])
    return False


def order_pairs(db, table, rows, field, field_via, after, via):
    """(field, after) values per generated row, following foreign keys on either side."""
    find = find_in(db)

    def read(row, path, name):
        if not path:
            return row.get(name)
        try:
            return follow(path, row, find, f"{table}.{name}")[name]
        except ValueError:
            return None

    field_path = foreign_key_path(db, table, field_via) if field_via else None
    after_path = foreign_key_path(db, table, via) if via else None
    return [(read(r, field_path, field), read(r, after_path, after)) for r in rows]


def rows_of(db, table):
    return [dict(row) for row in db.execute(f"SELECT * FROM {q(table)}")]


def generated_rows(db, seed_db, table):
    """Rows the expansion added, as the multiset difference from the seed."""
    seed = Counter(tuple(sorted(r.items())) for r in rows_of(seed_db, table))
    added = []
    for row in rows_of(db, table):
        key = tuple(sorted(row.items()))
        if seed[key]:
            seed[key] -= 1
        else:
            added.append(row)
    return added


def check(checks, name, passed, **detail):
    checks.append({"id": name, "passed": bool(passed), **detail})


def realism_audit(db, seed_db, schema, recipe):
    entities = {e.table: e for e in recipe.entities}
    tables = {t["name"]: t for t in schema["tables"]}
    added = {}
    for name, table in tables.items():
        if db.execute(f"SELECT count(*) FROM {q(name)}").fetchone()[0] > table["count"]:
            added[name] = generated_rows(db, seed_db, name)
    key_columns = {
        (t["name"], c["name"])
        for t in schema["tables"]
        for c in t["columns"]
        if (c["pk"] or c["unique"]) and not c["hidden"]
    }
    key_values = {
        (t, c): {r[0] for r in db.execute(f"SELECT {q(c)} FROM {q(t)}") if isinstance(r[0], str)}
        for t, c in key_columns
    }
    seed_key_values = {
        (t, c): {
            r[0] for r in seed_db.execute(f"SELECT {q(c)} FROM {q(t)}") if isinstance(r[0], str)
        }
        for t, c in key_columns
    }
    report = []
    for name, rows in added.items():
        table, entity = tables[name], entities[name]
        profile = table.get("profile", {})
        facts = profile.get("columns", {})
        seed = rows_of(seed_db, name)
        checks = []
        foreign = {fk["from"] for fk in table["foreign_keys"]}
        writable = [c for c in table["columns"] if not c["hidden"]]

        # Keys continue the seed's scheme, and no text value is a placeholder.
        for column in writable:
            field = column["name"]
            scheme = facts.get(field, {}).get("key_scheme")
            if scheme and field not in foreign and not from_person(entities, tables, name, field):
                regex = key_regex(scheme)
                bad = [
                    r[field]
                    for r in rows
                    if r[field] is not None and not regex.match(str(r[field]))
                ]
                check(
                    checks,
                    f"key_format:{field}",
                    not bad,
                    scheme=scheme,
                    violations=len(bad),
                    examples=bad[:3],
                )
        placeholders = [
            (c["name"], r[c["name"]])
            for r in rows
            for c in writable
            if isinstance(r[c["name"]], str)
            and (
                r[c["name"]].startswith(PLACEHOLDER_PREFIX)
                or ("@" in r[c["name"]] and PLACEHOLDER_DOMAINS.search(r[c["name"]]))
            )
        ]
        check(
            checks,
            "no_placeholders",
            not placeholders,
            violations=len(placeholders),
            examples=placeholders[:3],
        )

        # New keys never name a record of another table, unless the seed's keys already overlap.
        for column in writable:
            field = column["name"]
            if (name, field) not in key_columns or field in foreign:
                continue
            mine = {r[field] for r in rows if isinstance(r[field], str)}
            for other in key_columns:
                if other[0] == name:
                    continue
                shared = mine & key_values[other]
                seed_shared = seed_key_values[(name, field)] & seed_key_values[other]
                if shared and not seed_shared:
                    check(
                        checks,
                        f"key_collision:{field}:{other[0]}.{other[1]}",
                        False,
                        violations=len(shared),
                        examples=sorted(shared)[:3],
                    )

        # Whole seed rows are not copied.
        free = [
            c["name"]
            for c in writable
            if not (c["pk"] or c["unique"])
            and c["name"] not in foreign
            and entity.generators[c["name"]].kind not in STATED
        ]
        if len(free) >= MIN_ROW_FIELDS and seed:
            seed_tuples = {tuple(r[f] for f in free) for r in seed}
            copied = sum(tuple(r[f] for f in free) in seed_tuples for r in rows)
            share = copied / len(rows)
            check(
                checks,
                "copied_seed_rows",
                share <= MAX_COPIED_ROWS,
                fields=free,
                share=round(share, 4),
                limit=MAX_COPIED_ROWS,
            )

        for column in writable:
            field = column["name"]
            gen = entity.generators[field]
            if field in foreign or column["pk"] or column["unique"]:
                continue
            seed_values = [r[field] for r in seed]
            new_values = [r[field] for r in rows]
            present = [v for v in seed_values if v is not None]
            distinct = set(present)

            # Mostly unique seed values, such as names or timestamps, are not reused. Places
            # repeat in real data, so cities, regions, countries and postal codes may.
            if (
                gen.kind not in STATED
                and column_role(field) not in PLACE_ROLES
                and len(distinct) >= MIN_FREE_DISTINCT
                and len(distinct) >= MIN_FREE_RATIO * len(present)
            ):
                values = [v for v in new_values if v is not None]
                reuse = sum(v in distinct for v in values) / len(values) if values else 0
                # Seed dates that fill most days of their range leave no unused date to pick.
                limit = MAX_SEED_REUSE
                dated = facts.get(field, {}).get("temporal")
                if dated:
                    span = (parse_temporal(dated["max"]) - parse_temporal(dated["min"])).days + 1
                    days = len({parse_temporal(v) for v in distinct})
                    limit = max(limit, min(1, days / span + 0.1))
                check(
                    checks,
                    f"seed_value_reuse:{field}",
                    reuse <= limit,
                    share=round(reuse, 4),
                    limit=round(limit, 4),
                )

            # Nullable columns keep the seed's share of missing values.
            if (
                gen.kind not in STATED
                and not column["notnull"]
                and len(seed_values) >= MIN_RATE_ROWS
                and len(new_values) >= MIN_RATE_ROWS
            ):
                p_seed = seed_values.count(None) / len(seed_values)
                p_new = new_values.count(None) / len(new_values)
                pooled = (seed_values.count(None) + new_values.count(None)) / (
                    len(seed_values) + len(new_values)
                )
                se = math.sqrt(pooled * (1 - pooled) * (1 / len(seed_values) + 1 / len(new_values)))
                limit = 3 * se + NULL_SLACK
                check(
                    checks,
                    f"null_rate:{field}",
                    abs(p_new - p_seed) <= limit,
                    seed=round(p_seed, 4),
                    generated=round(p_new, 4),
                    limit=round(limit, 4),
                )

            # Dates spread like the seed's instead of piling onto a few days.
            dated = facts.get(field, {}).get("temporal")
            if dated and dated["distinct"] > 1 and gen.kind not in STATED:
                values = [v for v in new_values if v is not None]
                if len(values) >= MIN_RATE_ROWS:
                    span = (parse_temporal(dated["max"]) - parse_temporal(dated["min"])).days + 1
                    ratio = dated["distinct"] / max(1, len(present))
                    need = math.floor(0.5 * min(ratio * len(values), span))
                    check(
                        checks,
                        f"date_variety:{field}",
                        len(set(values)) >= need,
                        distinct=len(set(values)),
                        required=need,
                    )

        # Fields the seed always copies from the parent row stay copied.
        for copy in profile.get("copied_fields", []):
            fk = copy["via"][0]
            parent = next(f for f in table["foreign_keys"] if f["from"] == fk)
            lookup = {
                r[0]: r[1]
                for r in db.execute(
                    f"SELECT {q(parent['to'])}, {q(copy['target_field'])} FROM {q(parent['table'])}"
                )
            }
            linked = [r for r in rows if r[fk] is not None]
            broken = [r for r in linked if lookup.get(r[fk]) != r[copy["field"]]]
            share = len(broken) / len(linked) if linked else 0
            check(
                checks,
                f"copied_field:{copy['field']}",
                share <= MAX_COPY_BREAKS,
                source=f"{parent['table']}.{copy['target_field']}",
                share=round(share, 4),
            )

        # Date orders that hold for every seed row hold for every generated row.
        for order in profile.get("temporal_orders", []):
            if order["via"]:
                fk = next(f for f in table["foreign_keys"] if f["from"] == order["via"][0])
                parents = {
                    r[0]: r[1]
                    for r in db.execute(
                        f"SELECT {q(fk['to'])}, {q(order['after'])} FROM {q(fk['table'])}"
                    )
                }
                pairs = [(r[order["field"]], parents.get(r[fk["from"]])) for r in rows]
                label = f"{fk['table']}.{order['after']}"
            else:
                pairs = [(r[order["field"]], r[order["after"]]) for r in rows]
                label = order["after"]
            bad = [
                (a, b)
                for a, b in pairs
                if temporal_key(a) and temporal_key(b) and temporal_key(a) < temporal_key(b)
            ]
            check(
                checks,
                f"date_order:{order['field']}>={label}",
                not bad,
                violations=len(bad),
                examples=bad[:3],
            )
        for order in entity.date_orders:
            pairs = order_pairs(
                db, name, rows, order.field, order.field_via, order.after, order.via
            )
            bad = [
                (a, b)
                for a, b in pairs
                if temporal_key(a) and temporal_key(b) and temporal_key(a) < temporal_key(b)
            ]
            left = ".".join([*order.field_via, order.field])
            right = ".".join([*order.via, order.after])
            check(
                checks,
                f"reviewed_date_order:{left}>={right}",
                not bad,
                violations=len(bad),
                examples=bad[:3],
                evidence=order.evidence,
            )

        # People have unique full names and emails that differ from the seed's.
        roles = {f: g.role for f, g in entity.generators.items() if g.kind == "person"}
        names = [f for f, r in roles.items() if r == "full_name"]
        firsts = [f for f, r in roles.items() if r == "first_name"]
        lasts = [f for f, r in roles.items() if r == "last_name"]
        emails = [f for f, r in roles.items() if r == "email"]

        def people(source, firsts=firsts, lasts=lasts, names=names):
            if names:
                return [str(r[names[0]]).casefold() for r in source]
            if firsts and lasts:
                return [f"{r[firsts[0]]} {r[lasts[0]]}".casefold() for r in source]
            return []

        new_people, seed_people = people(rows), set(people(seed))
        if new_people:
            repeats = len(new_people) - len(set(new_people))
            reused = sum(p in seed_people for p in new_people)
            check(
                checks,
                "unique_people",
                not repeats and not reused,
                repeated=repeats,
                seed_names=reused,
            )
        if emails:
            values = [str(r[emails[0]]).casefold() for r in rows]
            seed_emails = {str(r[emails[0]]).casefold() for r in seed}
            repeats = len(values) - len(set(values))
            reused = sum(v in seed_emails for v in values)
            check(
                checks,
                "unique_emails",
                not repeats and not reused,
                repeated=repeats,
                seed_emails=reused,
            )
        # Business fields, compared by value shape, category, number bucket and date parts.
        fields = [
            c["name"]
            for c in writable
            if not (c["pk"] or c["unique"])
            and c["name"] not in foreign
            # People and copies of a parent's fields are judged in their own table.
            and entity.generators[c["name"]].kind not in {"person", "lookup"}
        ]
        if fields and len(seed) >= MIN_NOVELTY_ROWS and rows:
            real, generated = featurize(seed, rows, fields, facts)
            # A shape the seed never shows separates rows perfectly, however rare it is.
            reviewed = {f for f in fields if entity.generators[f].kind in {"choice", "conditional"}}
            for key, result in novel_features(real, generated, reviewed).items():
                check(checks, f"novel_values:{key}", result.pop("passed"), **result)
            # A lexical classifier cannot tell generated rows from seed rows.
            if len(seed) >= MIN_CLASSIFIER_ROWS:
                result = classify(real, generated)
                check(checks, "indistinguishable", result.pop("passed"), **result)
        report.append(
            {
                "table": name,
                "generated_rows": len(rows),
                "passed": all(c["passed"] for c in checks),
                "checks": checks,
            }
        )
    return {"passed": all(t["passed"] for t in report), "tables": report}


def row_features(row, fields, facts, categorical):
    features = {}
    for field in fields:
        value = row[field]
        dated = facts.get(field, {}).get("temporal")
        if value is None:
            features[field] = "null"
        elif field in categorical:
            features[field] = repr(value)
        elif dated and parse_temporal(value):
            day = parse_temporal(value)
            features[f"{field}:month"] = day.month
            features[f"{field}:weekday"] = day.weekday()
            features[f"{field}:time"] = value[11:13]
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            # Whole or fractional: 12.5 stored at two decimals is not a new precision.
            whole = float(value).is_integer()
            features[field] = f"{'-' if value < 0 else ''}{bucket(abs(value))}:{int(whole)}"
        else:
            features[field] = f"{shape(value)[:16]}:{len(str(value)) // 4}"
    return features


def featurize(seed, rows, fields, facts):
    categorical = set()
    for field in fields:
        values = [r[field] for r in seed if r[field] is not None]
        distinct = len(set(values))
        if distinct <= MAX_CATEGORIES and distinct <= 0.5 * max(1, len(values)):
            categorical.add(field)
    real = [row_features(r, fields, facts, categorical) for r in seed]
    generated = [row_features(r, fields, facts, categorical) for r in rows]
    return real, generated


def novel_features(real, generated, reviewed):
    """Generated feature values the seed never shows, against the seed's own missing mass.

    The Good-Turing estimate of how often a new seed row would show an unseen value is the
    share of seed rows whose value occurs once. Fields whose values a reviewer listed are
    exempt: a reviewed choice may add a value on purpose.
    """
    results = {}
    keys = sorted({k for row in real for k in row} | {k for row in generated for k in row})
    for key in keys:
        if key.partition(":")[0] in reviewed:
            continue
        seen = Counter(row[key] for row in real if key in row)
        values = [row[key] for row in generated if key in row]
        if not values:
            continue
        size = sum(seen.values())
        if not size:
            results[key] = {"novel_share": 1.0, "limit": 0.0, "examples": values[:3]}
            continue
        missing = sum(1 for count in seen.values() if count == 1) / size
        limit = missing + 3 * math.sqrt(missing * (1 - missing) / size) + NOVELTY_SLACK
        novel = [v for v in values if v not in seen]
        results[key] = {
            "novel_share": round(len(novel) / len(values), 4),
            "seed_missing_mass": round(missing, 4),
            "limit": round(limit, 4),
            "examples": [v for v, _ in Counter(novel).most_common(3)],
        }
    for result in results.values():
        result["passed"] = result["novel_share"] <= result["limit"]
    return results


def classify(real, generated):
    """Held-out AUC of a naive Bayes classifier over value shapes and categories."""
    result = two_sample(real, generated, permutations=5)
    return {
        "auc": result["auc"],
        "limit": PASS_AUC,
        "rows_per_side": result["records_per_side"],
        "null_auc_95th_percentile": result["null_auc_95th_percentile"],
        "most_revealing": result["most_revealing_features"][:4],
        "passed": result["passed"],
    }


def failures(result):
    return [
        f"{t['table']}.{c['id']}" for t in result["tables"] for c in t["checks"] if not c["passed"]
    ]
