"""Compile predefined templates into parameterized SQL, never model-written code."""

from .database import quote as q
from .relational import validate_relationships


def validate_references(recipe, schema):
    tables = {t["name"]: {c["name"] for c in t["columns"]} for t in schema["tables"]}

    def field(table, name):
        if table not in tables or name not in tables[table]:
            raise ValueError(f"Unknown field: {table}.{name}")

    for entity in recipe.entities:
        if entity.table not in tables:
            raise ValueError(f"Unknown table: {entity.table}")
        for name, gen in entity.generators.items():
            field(entity.table, name)
            if gen.kind == "reference":
                field(gen.target_table, gen.target_field)
    for rule in recipe.rules:
        if rule.table not in tables:
            raise ValueError(f"Unknown table: {rule.table}")
        for name in (
            rule.field,
            rule.other,
            rule.group_field,
            rule.amount_field,
            rule.status_field,
        ):
            if name:
                field(rule.table, name)
        if rule.target_table:
            field(rule.target_table, rule.target_field)
        if rule.capacity_field:
            field(rule.target_table, rule.capacity_field)
    return validate_relationships(recipe, schema)


def violations(db, rule):
    t, params = q(rule.table), []
    if rule.template == "plausibility":
        return None
    if rule.template == "range":
        f = q(rule.field)
        terms = [f"{f} IS NULL", f"typeof({f}) NOT IN ('integer','real')"]
        for op, value in (("<", rule.min), (">", rule.max)):
            if value is not None:
                terms.append(f"{f} {op} ?")
                params.append(value)
        sql = f"SELECT count(*) FROM {t} WHERE " + " OR ".join(terms)
    elif rule.template == "allowed_values":
        f = q(rule.field)
        params = rule.values
        sql = f"SELECT count(*) FROM {t} WHERE {f} IS NULL OR {f} NOT IN ({','.join('?' for _ in params)})"
    elif rule.template == "relationship":
        f = q(rule.field)
        sql = f"SELECT count(*) FROM {t} s WHERE s.{f} IS NOT NULL AND NOT EXISTS (SELECT 1 FROM {q(rule.target_table)} p WHERE p.{q(rule.target_field)} = s.{f})"
    elif rule.template == "field_order":
        f, other = q(rule.field), q(rule.other)
        sql = f"SELECT count(*) FROM {t} WHERE {f} IS NULL OR {other} IS NULL OR NOT ({f} {rule.operator} {other})"
    else:
        invalid = db.execute(
            f"SELECT count(*) FROM {t} WHERE {q(rule.amount_field)} IS NULL OR typeof({q(rule.amount_field)}) NOT IN ('integer','real') OR {q(rule.amount_field)} < 0"
        ).fetchone()[0]
        invalid += db.execute(
            f"SELECT count(*) FROM {q(rule.target_table)} WHERE {q(rule.capacity_field)} IS NULL OR typeof({q(rule.capacity_field)}) NOT IN ('integer','real') OR {q(rule.capacity_field)} < 0"
        ).fetchone()[0]
        if invalid:
            return invalid
        # Capacity is a sum of allocations per resource, optionally filtered by status.
        where = ""
        if rule.status_field:
            params = rule.statuses
            where = f"WHERE {q(rule.status_field)} IN ({','.join('?' for _ in params)})"
        sql = f"""SELECT count(*) FROM (
          SELECT {q(rule.group_field)} resource, sum({q(rule.amount_field)}) used
          FROM {t} {where} GROUP BY {q(rule.group_field)}
        ) a LEFT JOIN {q(rule.target_table)} p ON p.{q(rule.target_field)} = a.resource
        WHERE p.{q(rule.target_field)} IS NULL OR p.{q(rule.capacity_field)} IS NULL
          OR a.used > p.{q(rule.capacity_field)}"""
    return db.execute(sql, params).fetchone()[0]


def audit(db, rules):
    checks = [
        {
            "id": r.id,
            "template": r.template,
            "violations": violations(db, r),
            "status": "pending_review" if r.template == "plausibility" else "checked",
        }
        for r in rules
    ]
    fk = [list(row) for row in db.execute("PRAGMA foreign_key_check")]
    integrity = [row[0] for row in db.execute("PRAGMA integrity_check")]
    return {
        "checks": checks,
        "foreign_key_violations": fk,
        "integrity": integrity,
        "hard_pass": not fk
        and integrity == ["ok"]
        and all(c["violations"] in (None, 0) for c in checks),
    }
