"""Plan and audit reviewed relationships over an immutable SQLite seed."""

import math
import random
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal, localcontext

from .database import foreign_key_groups
from .database import quote as q
from .spec import DEPENDENT_KINDS

ROUNDING = {"half_up": ROUND_HALF_UP, "half_even": ROUND_HALF_EVEN, "down": ROUND_DOWN}


class IneligibleReference(ValueError):
    pass


class Ownership:
    """The owned-children forest: one owner per child, bundles generated depth first."""

    def __init__(self, recipe):
        self.owner = {}
        self.rules = defaultdict(list)
        for rule in recipe.owned_children:
            if rule.child in self.owner:
                raise ValueError(f"{rule.id}: a child table needs exactly one owner")
            self.owner[rule.child] = rule
            self.rules[rule.parent].append(rule)
        self.order = {}
        for table in {rule.parent for rule in recipe.owned_children}:
            self.root(table)
        for root in sorted({self.root(table) for table in self.owner}):
            self._walk(root, [])

    def root(self, table):
        seen = set()
        while table in self.owner:
            if table in seen:
                raise ValueError(f"Owned children form a cycle through {table}")
            seen.add(table)
            table = self.owner[table].parent
        return table

    def _walk(self, table, sequence):
        self.order[table] = len(sequence)
        sequence.append(table)
        for rule in self.rules[table]:
            self._walk(rule.child, sequence)

    def ancestors(self, table):
        chain = []
        while table in self.owner:
            table = self.owner[table].parent
            chain.append(table)
        return chain


def lookup_path(tables, table, via):
    """Tables visited by a lookup that follows declared single-column foreign keys."""
    path = []
    for column in via:
        matches = [
            group[0]
            for group in foreign_key_groups(tables[table])
            if len(group) == 1 and group[0]["from"] == column and group[0]["to"] is not None
        ]
        if len(matches) != 1:
            raise ValueError(f"Lookup hop {table}.{column} is not one declared foreign key")
        path.append((column, matches[0]["table"], matches[0]["to"]))
        table = matches[0]["table"]
    return path


def early_fields(entity, totals=()):
    """Derived and conditional fields computable from proposed values alone.

    Their inputs are, transitively, sampled fields or context, never lookups, child totals or
    model output, so a parent can derive them, such as a key, before proposing children.
    """
    values = entity.generators | entity.context
    late = {"lookup", "model", "text"}
    ready = set()
    changed = True
    while changed:
        changed = False
        for name, gen in values.items():
            if name in ready or gen.kind not in DEPENDENT_KINDS:
                continue
            if all(
                field in ready
                or (
                    field in values
                    and field not in totals
                    and values[field].kind not in late | DEPENDENT_KINDS
                )
                or (field in entity.context and values[field].kind == "bound")
                for field in gen.inputs
            ):
                ready.add(name)
                changed = True
    return ready


def prereference_fields(entity, ready):
    """Lookups, derived and conditional values computable from ``ready`` fields alone.

    A reference can match on them, such as a hotel tier chosen from the guest's loyalty.
    """
    values = entity.generators | entity.context
    available = set(ready)
    changed = True
    while changed:
        changed = False
        for name, gen in values.items():
            if name in available:
                continue
            if (gen.kind == "lookup" and gen.via[0] in available) or (
                gen.kind in DEPENDENT_KINDS and set(gen.inputs) <= available
            ):
                available.add(name)
                changed = True
    return available - set(ready)


def validate_relationships(recipe, schema):
    tables = {table["name"]: table for table in schema["tables"]}
    columns = {name: {c["name"]: c for c in table["columns"]} for name, table in tables.items()}
    entities = {entity.table: entity for entity in recipe.entities}
    bound = defaultdict(set)

    def check_fields(table, fields):
        for name in fields:
            column = columns.get(table, {}).get(name)
            if column is None or column["opaque"]:
                raise ValueError(f"Unknown or opaque relational field: {table}.{name}")

    def bind(table, fields, label):
        check_fields(table, fields)
        for name in fields:
            if name in bound[table]:
                raise ValueError(f"{label}: multiple bindings for {table}.{name}")
            if name not in entities[table].generators:
                raise ValueError(f"{label}: {table}.{name} must be writable")
            bound[table].add(name)

    def check_join(source, target, fields, rule):
        if source not in entities or target not in entities or source == target:
            raise ValueError(f"{rule.id}: relationship requires two distinct recipe tables")
        check_fields(source, fields)
        check_fields(target, fields.values())
        if not any(set(key) <= set(fields.values()) for key in tables[target]["unique_keys"]):
            raise ValueError(f"{rule.id}: mapping must include a declared unique key of {target}")
        if rule.source == "schema":
            declared = [
                {fk["from"]: fk["to"] for fk in group}
                for group in foreign_key_groups(tables[source])
                if group[0]["table"] == target
            ]
            if fields not in declared:
                raise ValueError(f"{rule.id}: join is not a declared SQLite foreign key")

    ownership = Ownership(recipe)
    for rule in recipe.owned_children:
        check_join(rule.child, rule.parent, rule.fields, rule)
        bind(rule.child, rule.fields, rule.id)
        bind(rule.child, rule.copied_fields, rule.id)
        if rule.position_field in entities[rule.child].context:
            if entities[rule.child].context[rule.position_field].kind != "bound":
                raise ValueError(f"{rule.id}: a position context must be kind bound")
        elif rule.position_field:
            bind(rule.child, [rule.position_field], rule.id)
        check_fields(rule.parent, rule.copied_fields.values())
        bind(rule.parent, [total.field for total in rule.totals], rule.id)
        for total in rule.totals:
            check_fields(rule.child, total.factors)
            if any(columns[rule.child][name]["hidden"] for name in total.factors):
                raise ValueError(f"{rule.id}: total factors must be writable child fields")
        for slice_ in rule.coverage:
            check_fields(rule.parent, slice_.parent_fields)
            check_fields(rule.child, slice_.child_fields)

    refs = defaultdict(list)
    by_id = {rule.id: rule for rule in recipe.eligible_references}
    for rule in recipe.eligible_references:
        check_join(rule.table, rule.target_table, rule.fields, rule)
        if rule.scope == "bundle" and (
            rule.table not in ownership.owner
            or ownership.root(rule.table) != ownership.root(rule.target_table)
            or ownership.order.get(rule.target_table, 1e9) >= ownership.order[rule.table]
        ):
            raise ValueError(
                f"{rule.id}: bundle references must target a table generated earlier "
                "in the same owned bundle"
            )
        if rule.source == "schema" and rule.match:
            raise ValueError(f"{rule.id}: eligibility filters require reviewed business evidence")
        if rule.fields.keys() & rule.match.keys():
            raise ValueError(f"{rule.id}: fields populated by a reference cannot also filter it")
        # A match may also name a context value, such as a preferred tier.
        check_fields(rule.table, [m for m in rule.match if m not in entities[rule.table].context])
        check_fields(rule.target_table, rule.match.values())
        bind(rule.table, rule.fields, rule.id)
        refs[rule.table].append(rule)

    each = {}
    for rule in recipe.owned_children:
        if rule.count.each:
            ref = by_id.get(rule.count.each)
            if ref is None or ref.table != rule.child or ref.scope != "bundle" or ref.match:
                raise ValueError(
                    f"{rule.id}: count.each must name an unfiltered bundle reference of {rule.child}"
                )
            each[rule.child] = rule
            child = entities[rule.child]
            field = rule.count.variant_field
            if field in child.context:
                if child.context[field].kind != "bound":
                    raise ValueError(f"{rule.id}: a variant context must be kind bound")
            elif field:
                bind(rule.child, [field], rule.id)
            if rule.count.keep and rule.count.keep not in child.generators | child.context:
                raise ValueError(f"{rule.id}: keep must name a field or context of {rule.child}")
            if rule.count.keep and ownership.rules[rule.child]:
                raise ValueError(f"{rule.id}: kept children cannot own children of their own")
    owned = {rule.id: rule for rule in recipe.owned_children}
    for rule in recipe.owned_children:
        for case in rule.count.cases:
            for name in case.when:
                other = owned.get(name)
                if (
                    other is None
                    or other is rule
                    or other.parent != rule.parent
                    or other.count.each
                    or other.count.cases
                ):
                    raise ValueError(
                        f"{rule.id}: count cases read another weighted relationship of "
                        f"{rule.parent}, not {name}"
                    )
    for entity in recipe.entities:
        for name, gen in entity.context.items():
            other = owned.get(gen.relationship) if gen.kind == "child_count" else None
            if gen.kind == "child_count" and (
                other is None or entity.table not in (other.parent, other.child) or other.count.keep
            ):
                raise ValueError(
                    f"{entity.table}.{name}: child_count must name a planned relationship "
                    "that this table owns or belongs to"
                )
        for order in entity.date_orders:
            for via, field in ((order.field_via, order.field), (order.via, order.after)):
                target = lookup_path(tables, entity.table, via)[-1][1] if via else entity.table
                check_fields(target, [field])
    for entity in recipe.entities:
        if (entity.target_count is None) != (entity.table in each):
            raise ValueError(
                f"{entity.table}: leave target_count empty exactly when count.each sets it"
            )
        for name, gen in (entity.generators | entity.context).items():
            if gen.kind != "lookup":
                continue
            path = lookup_path(tables, entity.table, gen.via)
            check_fields(path[-1][1], [gen.target_field])
            first = entity.generators.get(gen.via[0])
            if first is None or first.kind in {"derived", "conditional", "lookup"}:
                raise ValueError(f"{entity.table}.{name}: a lookup starts from a sampled field")
        for group in entity.generation_groups:
            check_fields(table := entity.table, group.match.values())
            if not set(group.match) <= bound[table]:
                raise ValueError(f"{table}: group matches must use relationship-bound fields")
            owner = ownership.owner.get(table)
            if group.match_siblings and (
                owner is None or set(group.match_siblings) != set(owner.fields)
            ):
                raise ValueError(f"{table}: sibling matching needs the owner key fields")

    for entity in recipe.entities:
        table = entity.table
        explicit = {name for name, gen in entity.generators.items() if gen.kind == "bound"}
        if explicit != bound[table]:
            raise ValueError(
                f"{table}: bound generators must match relationship outputs "
                f"(expected {sorted(bound[table])}, got {sorted(explicit)})"
            )

    # Owned keys must be known before proposing children. Reference filters must
    # be available before model and arithmetic fields are evaluated.
    unavailable = defaultdict(set)
    for rule in recipe.owned_children:
        unavailable[rule.parent].update(total.field for total in rule.totals)
    for rule in recipe.owned_children:
        generators = entities[rule.parent].generators
        inputs = set(rule.fields.values()) | set(rule.copied_fields.values())
        early = early_fields(entities[rule.parent], unavailable[rule.parent])
        if any(
            key not in generators
            or (generators[key].kind in {"derived", "conditional", "lookup"} and key not in early)
            for key in inputs
        ):
            raise ValueError(
                f"{rule.id}: parent inputs must be writable and available before derivation"
            )
        if unavailable[rule.parent].intersection(inputs):
            raise ValueError(f"{rule.id}: parent bindings cannot copy a child total")
    for table, bindings in refs.items():
        entity = entities[table]
        outputs = {name for binding in bindings for name in binding.fields}
        ready = (
            {
                name
                for name, gen in entity.generators.items()
                if gen.kind not in {"derived", "conditional", "text", "model", "lookup"}
            }
            - outputs
            - unavailable[table]
        )
        ready |= {
            name
            for name, gen in entity.context.items()
            if gen.kind not in DEPENDENT_KINDS | {"lookup", "bound"}
        }
        ordered = []
        while bindings:
            ready |= prereference_fields(entity, ready)
            binding = next((item for item in bindings if item.match.keys() <= ready), None)
            if binding is None:
                raise ValueError(
                    f"{table}: eligibility filters must use fields available before sampling "
                    f"({', '.join(item.id for item in bindings)})"
                )
            bindings.remove(binding)
            ordered.append(binding)
            ready.update(binding.fields)
        refs[table] = ordered
    return refs


def plan_counts(rule, parents, children, observed, rng):
    policy = rule.count
    lower, upper = policy.minimum, policy.maximum
    if not parents * lower <= children <= parents * upper:
        raise ValueError(
            f"{rule.id}: {parents} new parents with {lower} to {upper} children each "
            f"require {parents * lower} to {parents * upper} new {rule.child} rows, requested {children}"
        )
    if not parents:
        return []
    if children in (parents * lower, parents * upper):
        return [children // parents] * parents
    weights = policy.weights or {n: weight for n, weight in observed.items() if lower <= n <= upper}
    if not weights:
        raise ValueError(
            f"{rule.id}: no observed child counts within bounds; supply explicit weights"
        )
    support, frequencies = zip(*sorted(weights.items()), strict=True)
    scale = max(frequencies)
    counts = rng.choices(support, weights=[weight / scale for weight in frequencies], k=parents)
    difference = children - sum(counts)
    if not difference:
        return counts

    # Prefer a change to another supported count before filling an exact-budget
    # remainder with counts permitted by the bounds alone.
    for slot in rng.sample(range(parents), parents):
        current = counts[slot]
        goal = current + difference
        index = bisect_right(support, goal) - 1 if difference > 0 else bisect_left(support, goal)
        counts[slot] = support[index]
        difference -= counts[slot] - current
        if not difference:
            return counts

    # Shift all draws by the same amount where bounds allow, then distribute
    # the remaining single units without favoring earlier parent slots.
    step = 1 if difference > 0 else -1
    slack = [upper - n if step == 1 else n - lower for n in counts]
    low, high = 0, max(slack)
    while low < high:
        shift = (low + high + 1) // 2
        if sum(min(room, shift) for room in slack) <= abs(difference):
            low = shift
        else:
            high = shift - 1
    moves = [min(room, low) for room in slack]
    eligible = [i for i, room in enumerate(slack) if room > low]
    for i in rng.sample(eligible, abs(difference) - sum(moves)):
        moves[i] += 1
    return [n + step * move for n, move in zip(counts, moves, strict=True)]


def plan_case_counts(rule, children, slot_weights, rng):
    """Counts per parent from each parent's own weights, adjusted to the exact child budget.

    Each parent keeps a count between the lowest and highest counts its weights name, so a
    parent whose case allows only zero children keeps zero.
    """
    supports = [sorted(weights) for weights in slot_weights]
    lows = [support[0] for support in supports]
    highs = [support[-1] for support in supports]
    if not sum(lows) <= children <= sum(highs):
        raise ValueError(
            f"{rule.id}: the weighted counts allow {sum(lows)} to {sum(highs)} new "
            f"{rule.child} rows, requested {children}"
        )
    counts = [
        rng.choices(list(weights), weights=list(weights.values()), k=1)[0]
        for weights in slot_weights
    ]
    difference = children - sum(counts)
    parents = len(counts)
    for slot in rng.sample(range(parents), parents):
        if not difference:
            return counts
        support, current = supports[slot], counts[slot]
        goal = current + difference
        if difference > 0:
            index = max(0, bisect_right(support, goal) - 1)
        else:
            index = min(len(support) - 1, bisect_left(support, goal))
        counts[slot] = support[index]
        difference -= counts[slot] - current
    while difference:
        step = 1 if difference > 0 else -1
        room = [i for i in range(parents) if lows[i] <= counts[i] + step <= highs[i]]
        for i in rng.sample(room, min(len(room), abs(difference))):
            counts[i] += step
            difference -= step
    return counts


def histogram(counts):
    return dict(sorted(Counter(counts).items()))


def aggregate(total, rows):
    with localcontext() as ctx:
        ctx.prec = 100
        result = Decimal(0)
        for row in rows:
            factors = [row[field] for field in total.factors]
            if any(
                type(value) not in (int, float) or not math.isfinite(value) for value in factors
            ):
                raise ValueError(f"{total.field}: total factors must be finite numbers")
            result += math.prod(Decimal(str(value)) for value in factors)
        return result.quantize(
            Decimal(1).scaleb(-total.precision), rounding=ROUNDING[total.rounding]
        )


def matches_total(total, parent, rows):
    value = parent[total.field]
    try:
        return type(value) in (int, float) and Decimal(str(value)) == aggregate(total, rows)
    except (ValueError, ArithmeticError):
        return False


def equality(left, right, mapping):
    # Apply the target column's affinity and collation, just as SQLite does
    # for a foreign key. Unary plus removes the source column's affinity.
    return " AND ".join(
        f"{right}.{q(target)} = +{left}.{q(source)}" for source, target in mapping.items()
    )


def root_identity(db, ownership, table, row):
    """The root table and rowid that own a persisted row through owned relationships."""
    while table in ownership.owner:
        rule = ownership.owner[table]
        where = " AND ".join(f"{q(target)} = ?" for target in rule.fields.values())
        found = db.execute(
            f"SELECT rowid, * FROM {q(rule.parent)} WHERE {where}",
            tuple(row[name] for name in rule.fields),
        ).fetchall()
        if len(found) != 1:
            return None
        table, row = rule.parent, dict(found[0])
    return table, row.get("rowid")


class ReferencePool:
    def __init__(self, rule, db, seed_db, ownership=None):
        self.rule = rule
        self.db = db
        self.seed = seed_db
        self.ownership = ownership
        self.table = q(rule.target_table)
        self.fields = ", ".join(q(name) for name in rule.fields.values())
        self.present = " AND ".join(f"{q(name)} IS NOT NULL" for name in rule.fields.values())
        self.cache = {}
        self.seed_bindings = None
        # Rows staged for the bundle being generated, set by the bundle generator.
        self.bundle = None
        # Audits read stored rows, so they check only matches on stored columns.
        stored = {row[1] for row in db.execute(f"PRAGMA table_xinfo({q(rule.table)})")}
        self.stored = rule.fields | {k: v for k, v in rule.match.items() if k in stored}
        # Targets already picked for each basket of the current bundle.
        self.baskets = {}
        self.baskets_bundle = None
        self.affinities = None
        self.ranks = None

    def used(self):
        """Target tuples already referenced, for exclusive references."""
        columns = ", ".join(q(name) for name in self.rule.fields)
        present = " AND ".join(f"{q(name)} IS NOT NULL" for name in self.rule.fields)
        taken = {
            tuple(r)
            for r in self.db.execute(f"SELECT {columns} FROM {q(self.rule.table)} WHERE {present}")
        }
        if self.bundle is not None:
            taken |= self.bundle.reserved[self.rule.id]
        return taken

    def staged_pool(self, row):
        rule = self.rule
        targets = list(rule.fields.values())
        return [
            tuple(staged[name] for name in targets)
            for staged in self.bundle.rows[rule.target_table]
            if all(staged[name] is not None for name in targets)
            and all(staged[target] == row[source] for source, target in rule.match.items())
        ]

    def sample(self, row, rng):
        rule = self.rule
        if all(name in row for name in rule.fields):
            # A per-reference child arrives with its reference already assigned.
            chosen = tuple(row[name] for name in rule.fields)
            if self.bundle is not None and rule.exclusive:
                self.bundle.reserved[rule.id].add(chosen)
            return dict(zip(rule.fields, chosen, strict=True))
        if rule.scope == "bundle":
            pool = self.staged_pool(row) if self.bundle is not None else []
        else:
            pool = self.pool(row)
        if rule.exclusive:
            taken = self.used()
            pool = [values for values in pool if values not in taken]
        if rule.basket_by:
            if self.baskets_bundle is not self.bundle:
                self.baskets, self.baskets_bundle = {}, self.bundle
            picked = self.baskets.setdefault(tuple(row[f] for f in rule.basket_by), [])
            if rule.distinct_in_basket:
                taken = set(picked)
                pool = [values for values in pool if values not in taken]
            for affinity in rule.affinity if picked and pool else ():
                if rng.random() < affinity.share:
                    group = self.affinity_of(affinity.field, picked[-1])
                    near = [v for v in pool if self.affinity_of(affinity.field, v) == group]
                    if near:
                        pool = near
                        break
        if not pool:
            raise IneligibleReference(
                f"{rule.id}: no eligible {rule.target_table} references for filter "
                f"{tuple(row[name] for name in rule.match)} (scope {rule.scope})"
            )
        if rule.popularity:
            ranks = self.popularity_ranks(rng)
            weights = [
                ranks.get(tuple(values), len(ranks) + 1) ** -rule.popularity for values in pool
            ]
            chosen = rng.choices(pool, weights)[0]
        else:
            chosen = rng.choice(pool)
        if rule.basket_by:
            picked.append(tuple(chosen))
        if self.bundle is not None and rule.exclusive:
            self.bundle.reserved[rule.id].add(tuple(chosen))
        return dict(zip(rule.fields, chosen, strict=True))

    def affinity_of(self, field, values):
        if self.affinities is None:
            self.affinities = {}
        if field not in self.affinities:
            self.affinities[field] = {
                tuple(r[:-1]): r[-1]
                for r in self.db.execute(
                    f"SELECT {self.fields}, {q(field)} FROM {self.table} WHERE {self.present}"
                )
            }
        return self.affinities[field].get(tuple(values))

    def popularity_ranks(self, rng):
        """Rank targets by seed references, most first; ties in a fixed random order."""
        if self.ranks is None:
            rule = self.rule
            used = Counter(
                tuple(r)
                for r in self.seed.execute(
                    f"SELECT {', '.join(q(f) for f in rule.fields)} FROM {q(rule.table)}"
                )
            )
            targets = [
                tuple(r)
                for r in self.db.execute(
                    f"SELECT DISTINCT {self.fields} FROM {self.table} WHERE {self.present} "
                    f"ORDER BY {self.fields}"
                )
            ]
            order = random.Random(rule.id).sample(targets, len(targets))
            order.sort(key=lambda values: -used[values])
            self.ranks = {values: rank for rank, values in enumerate(order, 1)}
        return self.ranks

    def pool(self, row):
        rule = self.rule
        key = tuple(row[name] for name in rule.match)
        if key not in self.cache:
            query = f"SELECT DISTINCT {self.fields} FROM {self.table} WHERE {self.present}"
            for name in rule.match.values():
                query += f" AND {q(name)} = ?"
            query += f" ORDER BY {self.fields}"
            if rule.scope == "seed":
                pool = list(self.seed.execute(query, key))
            elif rule.scope == "generated":
                # Compare the unfiltered seed bindings for scope membership.
                if self.seed_bindings is None:
                    self.seed_bindings = {
                        tuple(r)
                        for r in self.seed.execute(
                            f"SELECT {self.fields} FROM {self.table} WHERE {self.present}"
                        )
                    }
                pool = [
                    r for r in self.db.execute(query, key) if tuple(r) not in self.seed_bindings
                ]
            else:
                pool = list(self.db.execute(query, key))
            if len(self.cache) >= 128:
                self.cache.clear()
            self.cache[key] = [tuple(r) for r in pool]
        return self.cache[key]

    def same_bundle(self, row):
        """A bundle reference targets a generated row owned by the same root record."""
        rule = self.rule
        where = " AND ".join(f"{q(name)} = ?" for name in rule.fields.values())
        values = tuple(row[name] for name in rule.fields)
        if None in values:
            return False
        target = self.db.execute(f"SELECT * FROM {self.table} WHERE {where}", values).fetchall()
        in_seed = self.seed.execute(f"SELECT 1 FROM {self.table} WHERE {where}", values).fetchone()
        if len(target) != 1 or in_seed is not None:
            return False
        mine = root_identity(self.db, self.ownership, rule.table, row)
        theirs = root_identity(self.db, self.ownership, rule.target_table, dict(target[0]))
        return mine is not None and mine == theirs

    def validate_row(self, row, scope):
        if scope == "bundle":
            return self.validate_row(row, "all") and self.same_bundle(row)
        mapping = self.stored
        params = tuple(row[name] for name in mapping)
        predicate = " AND ".join(f"{q(name)} = ?" for name in mapping.values())
        query = f"SELECT 1 FROM {self.table} WHERE {predicate} LIMIT 1"
        eligible = self.db.execute(query, params).fetchone() is not None
        if not eligible or scope == "all":
            return eligible
        seed_predicate = " AND ".join(f"{q(name)} = ?" for name in self.rule.fields.values())
        seed_match = (
            self.seed.execute(
                f"SELECT 1 FROM {self.table} WHERE {seed_predicate} LIMIT 1",
                tuple(row[name] for name in self.rule.fields),
            ).fetchone()
            is not None
        )
        return seed_match == (scope == "seed")

    def snapshot(self):
        rule = self.rule
        fields = list(self.stored)
        return Counter(
            tuple(row)
            for row in self.db.execute(f"SELECT {', '.join(map(q, fields))} FROM {q(rule.table)}")
        )

    def seed_exceptions(self, original):
        fields = list(self.stored)
        return {
            values: count
            for values, count in original.items()
            if not self.validate_row(dict(zip(fields, values, strict=True)), "all")
        }

    def report(self, original, seed_exceptions):
        rule = self.rule
        fields = list(self.stored)
        current = self.snapshot()
        affected_seed, new_bad = [], []
        seed_missing = sum((original - current).values())
        for values, count in current.items():
            row = dict(zip(fields, values, strict=True))
            inherited = min(original[values], count)
            if inherited and values not in seed_exceptions and not self.validate_row(row, "all"):
                affected_seed.append((values, inherited))
            if (
                count > inherited
                and rule.scope != "bundle"
                and not self.validate_row(row, rule.scope)
            ):
                new_bad.append((values, count - inherited))
        if rule.scope == "bundle":
            # Bundle membership depends on the whole row, not only the reference fields.
            seed_rows = Counter(
                tuple(r) for r in self.seed.execute(f"SELECT * FROM {q(rule.table)}")
            )
            cursor = self.db.execute(f"SELECT * FROM {q(rule.table)}")
            names = [c[0] for c in cursor.description]
            for values in cursor:
                if seed_rows[tuple(values)]:
                    seed_rows[tuple(values)] -= 1
                    continue
                row = dict(zip(names, values, strict=True))
                if not self.validate_row(row, "bundle"):
                    new_bad.append((tuple(row[name] for name in fields), 1))
        reused = []
        if rule.exclusive:
            targets = Counter()
            for values, count in current.items():
                key = values[: len(rule.fields)]
                if None not in key:
                    targets[key] += count
            seed_targets = Counter()
            for values, count in original.items():
                key = values[: len(rule.fields)]
                if None not in key:
                    seed_targets[key] += count
            reused = [
                (key, count)
                for key, count in targets.items()
                if count > 1 and count > seed_targets[key]
            ]
        return {
            "id": rule.id,
            "relationship": rule.model_dump(),
            "seed_rows": sum(original.values()),
            "generated_rows": sum((current - original).values()),
            "seed_rows_missing": seed_missing,
            "seed_exceptions": sum(seed_exceptions.values()),
            "seed_exception_examples": list(seed_exceptions.items())[:20],
            "affected_seed_violations": sum(n for _, n in affected_seed),
            "affected_seed_violation_examples": affected_seed[:20],
            "seed_distinct_tuples": len(original),
            "generated_distinct_tuples": len(current - original),
            "generated_violations": sum(n for _, n in new_bad),
            "generated_violation_examples": new_bad[:20],
            "exclusive_reuses": len(reused),
            "exclusive_reuse_examples": reused[:20],
            "passed": not new_bad and not seed_missing and not affected_seed and not reused,
        }


@dataclass
class ParentRows:
    parent: dict
    children: list[dict] = field(default_factory=list)


def owned_snapshot(db, rule):
    """Scan each child once and look up its owner using the target's unique key."""
    parent, child = q(rule.parent), q(rule.child)
    key_names = list(rule.fields.values())
    records = {}
    for parent_row in db.execute(f"SELECT * FROM {parent}"):
        owner = dict(parent_row)
        key = tuple(owner[name] for name in key_names)
        if None in key or key in records:
            raise ValueError(f"{rule.id}: owned parent keys must be unique and non-null")
        records[key] = ParentRows(owner)

    key_columns = ", ".join(f"p.{q(name)}" for name in key_names)
    join = equality("c", "p", rule.fields)
    unmatched = Counter()
    cursor = db.execute(f"SELECT {key_columns}, c.* FROM {child} c LEFT JOIN {parent} p ON {join}")
    child_fields = [column[0] for column in cursor.description[len(key_names) :]]
    for row in cursor:
        key = tuple(row[: len(key_names)])
        values = dict(zip(child_fields, row[len(key_names) :], strict=True))
        if key[0] is None:
            unmatched[tuple(values[name] for name in rule.fields)] += 1
        else:
            records[key].children.append(values)
    return records, unmatched


def check_parent_key(db, rule, key, child):
    values = tuple(child[name] for name in rule.fields)
    if values == key:
        return True
    # A bound child field may have a different storage affinity than the owner key.
    where = " AND ".join(f"{q(name)} = ?" for name in rule.fields.values())
    row = db.execute(f"SELECT 1 FROM {q(rule.parent)} WHERE {where} AND {where}", key + values)
    return row.fetchone() is not None


def owned_errors(rule, records, expected=None):
    errors = []
    for key, record in records.items():
        count = len(record.children)
        if expected is not None and count != expected:
            errors.append((key, f"has {count} children, expected {expected}"))
        elif expected is None and not rule.count.minimum <= count <= rule.count.maximum:
            errors.append((key, f"has {count} children outside reviewed bounds"))
        if mismatched_copy(rule, record):
            errors.append((key, "copied child value disagrees with parent"))
        stored = all(rule.position_field in child for child in record.children)
        if (
            rule.position_field
            and stored
            and sorted(child[rule.position_field] for child in record.children)
            != list(range(count))
        ):
            errors.append((key, f"{rule.position_field} values are not 0 to {count - 1}"))
        for total in rule.totals:
            if not matches_total(total, record.parent, record.children):
                errors.append((key, f"{total.field} disagrees with persisted children"))
    return errors


def mismatched_copy(rule, record):
    return any(
        child[child_field] != record.parent[parent_field]
        for child in record.children
        for child_field, parent_field in rule.copied_fields.items()
    )


def joined_slices(rule, seed, generated):
    def groups(records, slice_):
        return [
            {"values": key, "count": count}
            for key, count in Counter(
                tuple(record.parent[name] for name in slice_.parent_fields)
                + tuple(child[name] for name in slice_.child_fields)
                for record in records.values()
                for child in record.children
            ).most_common()
        ]

    return [
        {
            **slice_.model_dump(),
            "seed": groups(seed, slice_),
            "generated": groups(generated, slice_),
        }
        for slice_ in rule.coverage
    ]


def each_errors(db, seed_db, rule, reference, ownership, generated):
    """A per-reference parent has exactly one child for each eligible bundle row."""
    target = reference.target_table
    targets = list(reference.fields.values())
    cursor = seed_db.execute(f"SELECT {', '.join(map(q, targets))} FROM {q(target)}")
    seed_keys = {tuple(r) for r in cursor}
    by_root = defaultdict(list)
    cursor = db.execute(f"SELECT * FROM {q(target)}")
    names = [c[0] for c in cursor.description]
    for values in cursor:
        row = dict(zip(names, values, strict=True))
        key = tuple(row[name] for name in targets)
        if key not in seed_keys and None not in key:
            by_root[root_identity(db, ownership, target, row)].append(key)
    errors = []
    variants = rule.count.variants or [None]
    field = rule.count.variant_field
    for key, record in generated.items():
        root = root_identity(db, ownership, rule.parent, record.parent)
        expected = sorted(
            ((values, variant) for variant in variants for values in by_root.get(root, [])),
            key=repr,
        )
        actual = sorted(
            (
                (
                    tuple(child[name] for name in reference.fields),
                    child.get(field) if field else None,
                )
                for child in record.children
            ),
            key=repr,
        )
        if rule.count.keep:
            # Kept children use each drawn row and variant at most once.
            if len(set(actual)) != len(actual) or not set(actual) <= set(expected):
                errors.append(
                    (key, f"children repeat or leave the bundle's {target} rows and variants")
                )
        elif actual != expected:
            errors.append((key, f"children do not reference each {target} in the bundle once"))
    return errors


def owned_report(
    db, rule, seed, seed_orphans, planned=None, coverage=True, seed_db=None, context=None
):
    final, final_orphans = owned_snapshot(db, rule)
    generated = {key: record for key, record in final.items() if key not in seed}
    touched = {
        key
        for key, record in seed.items()
        if key not in final
        or record.parent != final[key].parent
        or Counter(tuple(c.values()) for c in record.children)
        != Counter(tuple(c.values()) for c in final[key].children)
    }
    affected = {key: final[key] for key in touched if key in final}
    bad_seed = [
        (key, total.field)
        for key, record in seed.items()
        for total in rule.totals
        if not matches_total(total, record.parent, record.children)
    ]
    bad_affected = [
        (key, total.field)
        for key, record in affected.items()
        for total in rule.totals
        if not matches_total(total, record.parent, record.children)
    ]
    bad_generated = owned_errors(rule, generated)
    if rule.count.each:
        reference, ownership = context
        bad_generated += each_errors(db, seed_db, rule, reference, ownership, generated)
    seed_copy_exceptions = [key for key, record in seed.items() if mismatched_copy(rule, record)]
    if planned is not None:
        for key in generated.keys() | planned.keys():
            if key not in generated or len(generated[key].children) != planned.get(key):
                bad_generated.append((key, "persisted allocation disagrees with build plan"))
    new_orphans = final_orphans - seed_orphans
    return {
        "id": rule.id,
        "relationship": rule.model_dump(),
        "count_policy": "per_reference"
        if rule.count.each
        else "weighted"
        if rule.count.weights
        else "observed",
        "seed_child_counts": histogram(len(record.children) for record in seed.values()),
        "generated_child_counts": histogram(len(record.children) for record in generated.values()),
        "affected_seed_parents": len(touched),
        "affected_seed_examples": sorted(touched, key=repr)[:20],
        "seed_total_exceptions": len(bad_seed),
        "seed_total_exception_examples": bad_seed[:20],
        "seed_copy_exceptions": len(seed_copy_exceptions),
        "seed_copy_exception_examples": seed_copy_exceptions[:20],
        "affected_seed_total_violations": len(bad_affected),
        "affected_seed_total_violation_examples": bad_affected[:20],
        "seed_orphan_children": sum(seed_orphans.values()),
        "new_orphan_children": sum(new_orphans.values()),
        "generated_violations": len(bad_generated),
        "generated_violation_examples": bad_generated[:20],
        "joined_slices": joined_slices(rule, seed, generated) if coverage else [],
        "passed": not touched and not new_orphans and not bad_generated,
    }
