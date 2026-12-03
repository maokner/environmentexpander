"""Seed facts that a realistic expansion must keep: key schemes, dates and copied fields.

Everything here is measured from the imported database. Nothing is guessed from column
names except person roles, which only choose a reviewed generator and never a rule.
"""

import math
import re
from collections import Counter
from datetime import date, timedelta

from .places import is_us_country, is_us_state
from .spec import PATTERN_CLASSES

DATE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
DATETIME = re.compile(
    r"(\d{4}-\d{2}-\d{2})([ T])(\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)(Z|[+-]\d{2}:?\d{2})?\Z"
)
NUMBERED = re.compile(r"(.*?)(\d+)\Z")
# Smallest seed that can show a copied field or an ordering rather than a coincidence.
MIN_EVIDENCE_ROWS = 5


def parse_temporal(value):
    """The date of an ISO date or datetime string, else None."""
    if not isinstance(value, str):
        return None
    match = DATE.match(value) or DATETIME.match(value)
    if not match:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def shift_temporal(value, days):
    """Move an ISO date or datetime by whole days, keeping its exact format."""
    day = parse_temporal(value)
    if day is None or not days:
        return value
    return (day + timedelta(days=days)).isoformat() + value[10:]


def temporal_key(value):
    """Comparable form of an ISO date or datetime; date-only values sort at midnight."""
    if not isinstance(value, str) or parse_temporal(value) is None:
        return None
    return value[:10] + " " + (value[11:19] if len(value) > 10 else "00:00:00")


def temporal_profile(values):
    present = [v for v in values if v is not None]
    if len(present) < 2:
        return None
    days = [parse_temporal(v) for v in present]
    if any(d is None for d in days):
        return None
    distinct = len(set(present))
    low, high = min(days), max(days)
    span = (high - low).days
    # Jitter far enough to fill the gaps between observed dates, but stay inside the seed's
    # range. One observed date gets a month either way.
    jitter = 30 if span == 0 else min(365, max(1, math.ceil(2 * span / distinct)))
    return {
        "kind": "datetime" if any(len(v) > 10 for v in present) else "date",
        "min": low.isoformat(),
        "max": high.isoformat(),
        "distinct": distinct,
        "jitter_days": jitter,
    }


def char_class(ch):
    return next((t for t in "#?!" if ch in PATTERN_CLASSES[t]), None)


def positional_pattern(values):
    """One pattern for equal-length codes: a class per position, or the shared literal."""
    pattern = []
    for chars in zip(*values, strict=True):
        if len(set(chars)) == 1 and char_class(chars[0]) is None:
            pattern.append(chars[0])
            continue
        classes = {char_class(ch) for ch in chars}
        if None in classes:
            return None
        if classes <= {"#", "?"} and len(classes) == 2:
            pattern.append("%")
        elif len(classes) == 1:
            pattern.append(classes.pop())
        else:
            return None
    return "".join(pattern)


def key_scheme(values):
    """How the seed names its keys, so new keys continue the scheme rather than invent one.

    ``{"prefix", "width"}`` when every key is a shared prefix plus a number, so new keys
    continue the numbering; ``{"pattern"}`` when most keys share one length and a character
    class per position, such as random codes; otherwise None.
    """
    present = [v for v in values if v is not None]
    if not present or not all(isinstance(v, str) for v in present):
        return None
    parts = [NUMBERED.fullmatch(v) for v in present]
    if all(parts) and len({p.group(1) for p in parts}) == 1:
        widths = {len(p.group(2)) for p in parts}
        padded = any(p.group(2).startswith("0") for p in parts)
        return {
            "prefix": parts[0].group(1),
            "width": widths.pop() if len(widths) == 1 and padded else 0,
        }
    if len(present) < MIN_EVIDENCE_ROWS:
        # A few codes cannot show which characters vary; a shared number scheme can.
        return None
    lengths = Counter(len(v) for v in present)
    length, count = lengths.most_common(1)[0]
    if 2 * count <= len(present) and len(present) > 1:
        return None
    pattern = positional_pattern([v for v in present if len(v) == length])
    if pattern and any(token in pattern for token in PATTERN_CLASSES):
        return {"pattern": pattern}
    return None


def copied_fields(db, table, quote):
    """Child columns equal to a parent column through a declared foreign key in every seed row.

    Billing addresses that copy the customer's address are the usual case. Constant columns
    and keys are left out, since their equality says nothing about the parent.
    """
    name = table["name"]
    found = []
    groups = {}
    for fk in table["foreign_keys"]:
        groups.setdefault(fk["id"], []).append(fk)
    keys = {c["name"] for c in table["columns"] if c["pk"]}
    fk_columns = {fk["from"] for fk in table["foreign_keys"]}
    for group in groups.values():
        if len(group) != 1 or group[0]["to"] is None:
            continue
        fk = group[0]
        parent = fk["table"]
        parent_columns = [
            c["name"]
            for c in db.execute(f"PRAGMA table_info({quote(parent)})")
            if c["name"] != fk["to"]
        ]
        rows = db.execute(
            f"SELECT count(*) FROM {quote(name)} c JOIN {quote(parent)} p "
            f"ON c.{quote(fk['from'])} = p.{quote(fk['to'])}"
        ).fetchone()[0]
        if rows < MIN_EVIDENCE_ROWS:
            continue
        for column in table["columns"]:
            field = column["name"]
            if field in keys or field in fk_columns or column["hidden"]:
                continue
            distinct = db.execute(
                f"SELECT count(DISTINCT {quote(field)}) FROM {quote(name)}"
            ).fetchone()[0]
            if distinct < 2:
                continue
            for target in parent_columns:
                same = db.execute(
                    f"SELECT count(*) FROM {quote(name)} c JOIN {quote(parent)} p "
                    f"ON c.{quote(fk['from'])} = p.{quote(fk['to'])} "
                    f"WHERE c.{quote(field)} IS p.{quote(target)}"
                ).fetchone()[0]
                if same == rows:
                    found.append({"field": field, "via": [fk["from"]], "target_field": target})
                    break
    return found


def temporal_orders(db, table, temporal, quote):
    """Date pairs whose order holds in every seed row: within a row and to the parent row.

    ``temporal`` maps table name to its date columns. Each order reads ``field >= after``.
    """
    name = table["name"]
    mine = temporal.get(name, [])
    orders = []

    def holds(sql):
        total, ok = db.execute(sql).fetchone()
        return total >= MIN_EVIDENCE_ROWS and total == ok

    def ordered(left, right):
        return (
            f"(CASE WHEN length({left}) = 10 THEN {left} || ' 00:00:00' "
            f"ELSE replace(substr({left}, 1, 19), 'T', ' ') END) >= "
            f"(CASE WHEN length({right}) = 10 THEN {right} || ' 00:00:00' "
            f"ELSE replace(substr({right}, 1, 19), 'T', ' ') END)"
        )

    for field in mine:
        for after in mine:
            if field == after:
                continue
            a, b = quote(field), quote(after)
            sql = (
                f"SELECT count(*), coalesce(sum({ordered(a, b)}), 0) FROM {quote(name)} "
                f"WHERE {a} IS NOT NULL AND {b} IS NOT NULL"
            )
            if holds(sql):
                orders.append({"field": field, "after": after, "via": []})
    for fk in table["foreign_keys"]:
        if fk["to"] is None or sum(1 for f in table["foreign_keys"] if f["id"] == fk["id"]) != 1:
            continue
        for field in mine:
            for after in temporal.get(fk["table"], []):
                a, b = f"c.{quote(field)}", f"p.{quote(after)}"
                sql = (
                    f"SELECT count(*), coalesce(sum({ordered(a, b)}), 0) FROM {quote(name)} c "
                    f"JOIN {quote(fk['table'])} p ON c.{quote(fk['from'])} = p.{quote(fk['to'])} "
                    f"WHERE {a} IS NOT NULL AND {b} IS NOT NULL"
                )
                if holds(sql):
                    orders.append({"field": field, "after": after, "via": [fk["from"]]})
    return orders


def profile(db, tables, quote):
    """Add ``profile`` facts to each inspected table, measured from the seed rows."""
    temporal = {}
    for table in tables:
        facts = {}
        for column in table["columns"]:
            if column["hidden"] or column["opaque"]:
                continue
            field = quote(column["name"])
            values = [r[0] for r in db.execute(f"SELECT {field} FROM {quote(table['name'])}")]
            entry = {"distinct": len({v for v in values if v is not None})}
            texts = [v for v in values if isinstance(v, str)]
            if texts and len(texts) == sum(v is not None for v in values):
                # Share of US states or the US itself, so person fields know where people live.
                us = sum(is_us_country(v) or is_us_state(v) for v in texts)
                if us:
                    entry["us_place_share"] = round(us / len(texts), 4)
            if column["pk"] or column["unique"]:
                scheme = key_scheme(values)
                if scheme:
                    entry["key_scheme"] = scheme
            present = [v for v in values if v is not None]
            if present and all(
                isinstance(v, (int, float)) and not isinstance(v, bool) for v in present
            ):
                entry["numeric"] = {
                    "integral": all(isinstance(v, int) for v in present),
                    "decimals": min(
                        6,
                        max(
                            len(repr(v).partition(".")[2]) if isinstance(v, float) else 0
                            for v in present
                        ),
                    ),
                }
            elif texts and len(texts) == len(present):
                spaced = sum(" " in v.strip() for v in texts)
                entry["prose"] = round(spaced / len(texts), 4) if spaced else 0
                entry["mean_length"] = round(sum(map(len, texts)) / len(texts), 1)
            dated = temporal_profile(values)
            if dated:
                entry["temporal"] = dated
                temporal.setdefault(table["name"], []).append(column["name"])
            facts[column["name"]] = entry
        table["profile"] = {"columns": facts}
    for table in tables:
        table["profile"]["copied_fields"] = copied_fields(db, table, quote)
        table["profile"]["temporal_orders"] = temporal_orders(db, table, temporal, quote)
    return tables
