"""Generate and accept one parent and its owned children in a savepoint."""

import sqlite3
from collections import Counter, defaultdict, deque

from .record_generation import derivation_report
from .relational import (
    IneligibleReference,
    Ownership,
    ParentRows,
    ReferencePool,
    aggregate,
    check_parent_key,
    histogram,
    owned_errors,
    owned_report,
    owned_snapshot,
    plan_case_counts,
    plan_counts,
)
from .rules import violations

RETRYABLE = (sqlite3.IntegrityError, ValueError, ArithmeticError)


class Bundle:
    """Rows proposed for one root record, visible to bundle-scope references and lookups."""

    def __init__(self):
        self.rows = defaultdict(list)
        self.reserved = defaultdict(set)


class JoinedAudit:
    def __init__(self, db, seed, recipe):
        self.db = db
        self.seed = seed
        self.ownership = Ownership(recipe)
        references = {rule.id: rule for rule in recipe.eligible_references}
        self.owned = [(rule, *owned_snapshot(seed, rule)) for rule in recipe.owned_children]
        self.each = {
            rule.id: (references[rule.count.each], self.ownership)
            for rule in recipe.owned_children
            if rule.count.each
        }
        self.references = []
        for rule in recipe.eligible_references:
            baseline = ReferencePool(rule, seed, seed, self.ownership)
            original = baseline.snapshot()
            self.references.append(
                (
                    ReferencePool(rule, db, seed, self.ownership),
                    original,
                    baseline.seed_exceptions(original),
                )
            )
        self.recipe = recipe

    def report(self, planned=None, coverage=True):
        owned = [
            owned_report(
                self.db,
                rule,
                rows,
                seed_orphans,
                planned.get(rule.id) if planned is not None else None,
                coverage,
                self.seed,
                self.each.get(rule.id),
            )
            for rule, rows, seed_orphans in self.owned
        ]
        refs = [
            reference.report(original, exceptions)
            for reference, original, exceptions in self.references
        ]
        derived = derivation_report(self.db, self.seed, self.recipe) if coverage else []
        return {
            "owned_children": owned,
            "eligible_references": refs,
            "derived_fields": derived,
            "hard_pass": all(check["passed"] for check in owned + refs + derived),
        }


def owner_slots(counts):
    """Map each child ordinal to the parent ordinal that owns it."""
    return [slot for slot, count in enumerate(counts) for _ in range(count)]


def plan_bundles(recipe, tables, seed, rng):
    """Child counts per new parent, indexed by the parent's generation order.

    Nested parents are numbered by their order of generation within the whole build.
    A per-reference count equals the number of rows its bundle reference can draw, which
    the plan already fixes, so every count is known before any row is generated.
    """
    ownership = Ownership(recipe)
    added = {
        e.table: e.target_count - tables[e.table]["count"]
        for e in recipe.entities
        if e.target_count is not None
    }
    references = {rule.id: rule for rule in recipe.eligible_references}
    families = defaultdict(list)
    plans = {}
    depth = {rule.id: len(ownership.ancestors(rule.parent)) for rule in recipe.owned_children}
    # Rules whose count cases read sibling counts are planned after those siblings.
    pending = sorted(
        (rule for rule in recipe.owned_children if not rule.count.each), key=lambda r: depth[r.id]
    )
    while pending:
        rule = next(
            (
                r
                for r in pending
                if all(name in plans for case in r.count.cases for name in case.when)
            ),
            None,
        )
        if rule is None:
            raise ValueError("Count cases must read sibling counts that are planned first")
        pending.remove(rule)
        if rule.count.cases:
            parents = added[rule.parent]
            slot_weights = []
            for slot in range(parents):
                case = next(
                    (
                        c
                        for c in rule.count.cases
                        if all(plans[name][slot] == n for name, n in c.when.items())
                    ),
                    None,
                )
                slot_weights.append(case.weights if case else rule.count.weights)
            plans[rule.id] = plan_case_counts(rule, added[rule.child], slot_weights, rng)
            continue
        records, _ = owned_snapshot(seed, rule)
        observed = histogram(len(record.children) for record in records.values())
        plans[rule.id] = plan_counts(rule, added[rule.parent], added[rule.child], observed, rng)
    owner = {rule.child: rule for rule in recipe.owned_children}
    slots = {}

    def root_slot(table, slot):
        while table in owner:
            rule = owner[table]
            if rule.id not in slots:
                slots[rule.id] = owner_slots(plans[rule.id])
            slot = slots[rule.id][slot]
            table = rule.parent
        return slot

    for rule in sorted(recipe.owned_children, key=lambda r: depth[r.id]):
        if not rule.count.each:
            continue
        target = references[rule.count.each].target_table
        if target not in added or owner[target].id not in plans:
            raise ValueError(f"{rule.id}: count.each needs a planned count for {target}")
        per_root = Counter(root_slot(target, slot) for slot in range(added[target]))
        # One child per drawn row and variant; with keep, this is each parent's maximum.
        variants = len(rule.count.variants) or 1
        counts = [
            per_root[root_slot(rule.parent, slot)] * variants for slot in range(added[rule.parent])
        ]
        bad = [
            n
            for n in counts
            if not rule.count.keep and not rule.count.minimum <= n <= rule.count.maximum
        ]
        if bad:
            raise ValueError(
                f"{rule.id}: per-reference counts {sorted(set(bad))} fall outside "
                f"{rule.count.minimum} to {rule.count.maximum}"
            )
        plans[rule.id] = counts
        added[rule.child] = sum(counts)
    for rule in recipe.owned_children:
        families[rule.parent].append((rule, plans[rule.id]))
    return families, {table: tables[table]["count"] + n for table, n in added.items()}


def rejection(db, rules):
    bad = [
        rule.id
        for rule in rules
        if rule.template != "plausibility"
        and not (rule.template == "relationship" and rule.source == "schema")
        and violations(db, rule)
    ]
    if bad:
        raise ValueError("violated " + ", ".join(bad))


def check_reference_rows(sampler, persisted):
    for reference in sampler.references:
        if not reference.validate_row(persisted, reference.rule.scope):
            raise ValueError(f"{reference.rule.id}: persisted row has no eligible reference")


def check_side_effects(db, joined, changes, writes, planned, allocations=()):
    if db.total_changes - changes != writes and joined is not None:
        if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ValueError("trigger side effects violated a SQLite foreign key")
        attempted = {
            **planned,
            **{rule.id: {**planned[rule.id], key: count} for rule, key, count in allocations},
        }
        checks = joined.report(attempted, coverage=False)
        bad = [
            c["id"]
            for c in checks["owned_children"] + checks["eligible_references"]
            if not c["passed"]
        ]
        if bad:
            raise ValueError("trigger side effects violated " + ", ".join(bad))


def report_progress(solver, progress, rejected):
    accepted = len(solver.accepted_rows)
    remaining = solver.entity.target_count - solver.table["count"]
    if progress is not None and (accepted % solver.recipe.batch_size == 0 or accepted == remaining):
        progress(
            {
                "table": solver.entity.table,
                "accepted": accepted,
                "target": remaining,
                "rejected": rejected,
            }
        )


def rollback(db, savepoint, error):
    if not db.in_transaction:
        raise ValueError(f"SQLite rolled back the entire build: {error}") from error
    db.execute(f"ROLLBACK TO {savepoint}")
    db.execute(f"RELEASE {savepoint}")


def grow_table(db, sampler, recipe, rules, joined, planned, progress):
    remaining = sampler.entity.target_count - sampler.table["count"]
    pending = deque()
    unfilled = deque(range(remaining))
    attempts = rejected = 0
    last_error = ""
    while unfilled or pending:
        attempts += 1
        if attempts > remaining * recipe.max_attempts:
            raise ValueError(
                f"Could not satisfy rules for {sampler.entity.table}: {last_error}. "
                "Adjust generators or rules."
            )
        if not pending:
            size = 1 if sampler.references else min(recipe.batch_size, len(unfilled))
            slots = [unfilled.popleft() for _ in range(size)]
            try:
                pending.extend(
                    zip(slots, sampler.propose(slots, attempts, last_error), strict=True)
                )
            except IneligibleReference as exc:
                rejected += 1
                last_error = str(exc)
                unfilled.extend(slots)
                continue
        slot, row = pending.popleft()
        db.execute("SAVEPOINT candidate")
        changes = db.total_changes
        try:
            sampler.derive(row)
            persisted = sampler.insert(row, returning=joined is not None)
            check_reference_rows(sampler, persisted)
            rejection(db, rules)
            check_side_effects(db, joined, changes, 1, planned)
            db.execute("RELEASE candidate")
        except RETRYABLE as exc:
            rollback(db, "candidate", exc)
            rejected += 1
            last_error = str(exc)
            unfilled.append(slot)
            continue
        sampler.accept(row)
        report_progress(sampler, progress, rejected)
    return sampler.report(rejected)


def grow_bundle(db, parent, families, samplers, recipe, rules, joined, planned, progress):
    """Generate each new root record with its whole owned subtree in one savepoint."""
    accepted = Counter()
    rejected = Counter()
    failures = Counter()
    attempts = 0
    last_error = ""
    remaining = parent.entity.target_count - parent.table["count"]
    every = [parent, *samplers.values()]

    def planned_for(table, slot):
        """Planned child counts of one new parent, which child_count contexts may read."""
        return {
            rule.id: counts[slot] for rule, counts in families.get(table, []) if not rule.count.keep
        }

    def propose_subtree(sampler, row, slot, bundle, staged_counts):
        """Propose, derive and total every descendant of one proposed row."""
        sampler.derive_early(row)
        nodes = []
        for rule, counts in families.get(sampler.entity.table, []):
            solver = samplers[rule.child]
            binding = {field: row[key] for field, key in rule.fields.items()}
            if any(value is None for value in binding.values()):
                raise ValueError(f"{rule.id}: null owned key")
            binding.update({field: row[key] for field, key in rule.copied_fields.items()})
            count = counts[slot]
            dynamic = bool(rule.count.keep)
            # "@siblings" is not a column; matched sample groups may read it.
            per_child = [
                dict(binding, **{"@siblings": None if dynamic else count}) for _ in range(count)
            ]
            if rule.count.each:
                reference = next(r for r in solver.references if r.rule.id == rule.count.each)
                pool = reference.staged_pool({})
                variants = rule.count.variants or [None]
                if len(pool) * len(variants) != count:
                    raise ValueError(f"{rule.id}: bundle has {len(pool)} rows, planned {count}")
                # Variant by variant, so a bill lists every plan charge before any fee.
                drawn = [(variant, values) for variant in variants for values in pool]
                for bound, (variant, values) in zip(per_child, drawn, strict=True):
                    bound.update(zip(reference.rule.fields, values, strict=True))
                    if rule.count.variant_field:
                        bound[rule.count.variant_field] = variant
            first_slot = accepted[rule.child] + staged_counts[rule.child]
            for index, bound in enumerate(per_child):
                bound["@counts"] = {} if dynamic else planned_for(rule.child, first_slot + index)
            if rule.position_field and not dynamic:
                for position, bound in enumerate(per_child):
                    bound[rule.position_field] = position
            children = []
            for offset in range(0, count, recipe.batch_size):
                first = accepted[rule.child] + staged_counts[rule.child] + offset
                length = min(recipe.batch_size, count - offset)
                children.extend(
                    solver.propose(
                        list(range(first, first + length)),
                        accepted[rule.child] + attempts,
                        last_error,
                        per_child[offset : offset + length],
                        sequence_offset=offset,
                    )
                )
            for reference in solver.references:
                sort = reference.rule.sort_in_basket and len(children) > 1
                if sort:
                    fields = list(reference.rule.fields)
                    ordered = sorted(
                        (tuple(child[f] for f in fields) for child in children),
                        key=lambda values: [(v is None, v) for v in values],
                    )
                    for child, values in zip(children, ordered, strict=True):
                        child.update(zip(fields, values, strict=True))
            if dynamic:
                # Candidates are derived first; those whose keep value is false are dropped,
                # and the rest are numbered in order.
                for child in children:
                    solver.derive(child)
                children = [child for child in children if child.get(rule.count.keep)]
                if not rule.count.minimum <= len(children) <= rule.count.maximum:
                    raise ValueError(
                        f"{rule.id}: {len(children)} kept children fall outside "
                        f"{rule.count.minimum} to {rule.count.maximum}"
                    )
                if rule.position_field:
                    for position, child in enumerate(children):
                        child[rule.position_field] = position
            subtrees = []
            for child in children:
                child_slot = accepted[rule.child] + staged_counts[rule.child]
                staged_counts[rule.child] += 1
                subtrees.append(propose_subtree(solver, child, child_slot, bundle, staged_counts))
                if not dynamic:
                    solver.derive(child)
                bundle.rows[rule.child].append(child)
            for total in rule.totals:
                value = aggregate(total, children)
                if (
                    "INT" in sampler.writable[total.field]["type"].upper()
                    and value != value.to_integral_value()
                ):
                    raise ValueError(f"{rule.id}: {total.field} requires an integral total")
                row[total.field] = (
                    int(value) if value == value.to_integral_value() else float(value)
                )
            nodes.append((rule, solver, list(zip(children, subtrees, strict=True))))
        return nodes

    def insert_subtree(persisted_parent, nodes, staged, allocations):
        for rule, solver, children in nodes:
            key = tuple(persisted_parent[name] for name in rule.fields.values())
            stored = ParentRows(persisted_parent)
            for child, subtree in children:
                stored_child = solver.insert(child, returning=True)
                check_reference_rows(solver, stored_child)
                if not check_parent_key(db, rule, key, stored_child):
                    raise ValueError(f"{rule.id}: persisted child has the wrong owner")
                stored.children.append(stored_child)
                solver.accept(child)
                staged.append((solver, child))
                insert_subtree(stored_child, subtree, staged, allocations)
            bad = owned_errors(rule, {key: stored}, len(children))
            if bad:
                raise ValueError(f"{rule.id}: {bad[0][1]}")
            allocations.append((rule, key, len(children)))

    for slot in range(remaining):
        for _ in range(recipe.max_attempts):
            attempts += 1
            staged = []
            bundle = Bundle()
            for sampler in every:
                sampler.bundle = bundle
                for reference in sampler.references:
                    reference.bundle = bundle
            staged_counts = Counter()
            db.execute("SAVEPOINT bundle")
            changes = db.total_changes
            try:
                row = parent.propose(
                    [slot],
                    attempts,
                    last_error,
                    [{"@counts": planned_for(parent.entity.table, slot)}],
                )[0]
                bundle.rows[parent.entity.table].append(row)
                nodes = propose_subtree(parent, row, slot, bundle, staged_counts)
                parent.derive(row)
                persisted = parent.insert(row, returning=True)
                check_reference_rows(parent, persisted)
                allocations = []
                insert_subtree(persisted, nodes, staged, allocations)
                rejection(db, rules)
                check_side_effects(db, joined, changes, 1 + len(staged), planned, allocations)
                db.execute("RELEASE bundle")
            except RETRYABLE as exc:
                rollback(db, "bundle", exc)
                for solver, child in reversed(staged):
                    solver.undo(child)
                rejected[parent.entity.table] += 1
                for table, count in staged_counts.items():
                    rejected[table] += count
                last_error = str(exc)
                failures[last_error] += 1
                continue

            parent.accept(row)
            report_progress(parent, progress, rejected[parent.entity.table])
            for rule, key, count in allocations:
                planned[rule.id][key] = count
            for table, count in staged_counts.items():
                accepted[table] += count
                if count:
                    report_progress(samplers[table], progress, rejected[table])
            break
        else:
            raise ValueError(
                f"Could not satisfy bundle for {parent.entity.table} at parent {slot + 1} "
                f"after {recipe.max_attempts} attempts: {last_error}"
            )
    for sampler in every:
        sampler.bundle = None
        for reference in sampler.references:
            reference.bundle = None
    return (
        rejected,
        {
            "parent": parent.entity.table,
            "accepted": remaining,
            "attempts": attempts,
            "rejected": attempts - remaining,
            "rejection_reasons": dict(failures),
            "planned_child_counts": {
                rule.id: histogram(counts)
                for rules in families.values()
                for rule, counts in rules
                if rule.child in samplers
            },
        },
    )
