"""Versioned recipes shared by the editor, model adapter, and CLI."""

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .coverage import SqliteBehavior
from .hidden_rules import HiddenRule

MAX_ADDED_ROWS = 100_000
PATTERN_CLASSES = {
    "#": "0123456789",
    "?": "abcdefghijklmnopqrstuvwxyz",
    "!": "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "%": "abcdefghijklmnopqrstuvwxyz0123456789",
}
# Placeholders in a derived text template: {name} or {name|filter}.
TEMPLATE_FIELD = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)(?:\|(lower|upper|slug|last_segment))?\}")
CONTEXT_KINDS = {
    # Bound context holds a value set by a relationship, such as a child's position.
    "bound",
    "choice",
    "integer",
    "number",
    "date",
    "pattern",
    "lookup",
    "derived",
    "conditional",
}
# Kinds computed after sampling from other values in the same row, in dependency order.
DEPENDENT_KINDS = {"derived", "conditional"}
Scalar = str | int | float | None


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


TEMPLATES = {
    "range": {"label": "Value range", "params": ["field", "min", "max"]},
    "allowed_values": {"label": "Allowed values", "params": ["field", "values"]},
    "relationship": {"label": "Relationship", "params": ["field", "target_table", "target_field"]},
    "field_order": {"label": "Field ordering", "params": ["field", "other", "operator"]},
    "capacity": {
        "label": "Capacity",
        "params": [
            "target_table",
            "target_field",
            "capacity_field",
            "group_field",
            "amount_field",
            "status_field",
            "statuses",
        ],
    },
    "plausibility": {"label": "Plausibility review", "params": ["guidance"]},
}


class Rule(Model):
    id: str = Field(min_length=1, max_length=100)
    template: Literal[
        "range", "allowed_values", "relationship", "field_order", "capacity", "plausibility"
    ]
    table: str
    field: str | None = None
    other: str | None = None
    operator: Literal["<", "<=", ">", ">=", "=="] = "<"
    min: float | None = None
    max: float | None = None
    values: list[str | int | float] = Field(default_factory=list)
    target_table: str | None = None
    target_field: str | None = None
    group_field: str | None = None
    amount_field: str | None = None
    capacity_field: str | None = None
    status_field: str | None = None
    statuses: list[str | int | float] = Field(default_factory=list)
    guidance: str = ""
    source: Literal["schema", "documented", "inferred", "manual"] = "manual"
    evidence: str = ""
    confirmed: bool = False

    @model_validator(mode="after")
    def complete(self):
        required = {
            "range": ["field"],
            "allowed_values": ["field", "values"],
            "relationship": ["field", "target_table", "target_field"],
            "field_order": ["field", "other"],
            "capacity": [
                "target_table",
                "target_field",
                "capacity_field",
                "group_field",
                "amount_field",
            ],
            "plausibility": ["guidance"],
        }[self.template]
        for name in required:
            if not getattr(self, name):
                raise ValueError(f"{self.id}: {name} is required")
        if self.template == "range" and self.min is None and self.max is None:
            raise ValueError("A range needs at least one bound")
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError("Minimum exceeds maximum")
        if bool(self.status_field) != bool(self.statuses):
            raise ValueError("Status field and statuses must be supplied together")
        return self


class ConditionalCase(Model):
    """Weights used when every named input equals its value; the first matching case wins."""

    when: dict[str, Scalar] = Field(min_length=1)
    weights: list[float] = Field(min_length=1)


class Generator(Model):
    kind: Literal[
        "sequence",
        "integer",
        "number",
        "choice",
        "sample",
        "reference",
        "text",
        "date",
        "model",
        "derived",
        "bound",
        "pattern",
        "lookup",
        "conditional",
        "person",
    ] = "sample"
    min: float = 0
    max: float = 100
    values: list[str | int | float | None] = Field(default_factory=list)
    weights: list[float] = Field(default_factory=list)
    sampling: Literal["frequency", "coverage"] = "frequency"
    prefix: str = ""
    # Sequence keys with a prefix continue the seed's numbering, zero-padded to this width.
    width: int = Field(default=0, ge=0, le=30)
    target_table: str | None = None
    target_field: str | None = None
    unique: bool = False
    value_format: Literal["none", "email", "date", "datetime", "json"] = "none"
    reference_scope: Literal["all", "generated"] = "all"
    precision: int = Field(default=2, ge=0, le=12)
    operation: Literal["sum", "product", "difference", "format"] = "sum"
    inputs: list[str] = Field(default_factory=list)
    # Derived text: placeholders name the inputs, with an optional lower, upper, slug or
    # last_segment filter; last_segment keeps the text after the last "_" or "-".
    template: str = Field(default="", max_length=500)
    # Pattern values replace each "#" with a random digit, e.g. "555-8##-####", each "?"
    # with a lowercase letter, each "!" with an uppercase letter and each "%" with a
    # lowercase letter or digit.
    pattern: str = Field(default="", max_length=100)
    # Lookups follow declared single-column foreign keys from this row, hop by hop,
    # and read target_field from the last row reached.
    via: list[str] = Field(default_factory=list, max_length=5)
    # Conditional choices: weights per matching case of the inputs, else the default weights.
    cases: list[ConditionalCase] = Field(default_factory=list, max_length=50)
    # Sampled ISO dates and datetimes move by up to this many days, within the seed's
    # range, so new rows keep the seed's distribution without reusing its exact dates.
    jitter_days: int = Field(default=0, ge=0, le=3650)
    # Sampled numbers move by a normal amount with this fraction of the seed's standard
    # deviation, inside the seed's range, rounded to ``precision`` decimal places.
    noise: float = Field(default=0, ge=0, le=1)
    # Sampled text keeps its layout but the last this many digits are new, such as the
    # line number of a phone copied with a seed address abroad.
    vary_digits: int = Field(default=0, ge=0, le=12)
    # Person fields share one realistic identity per row: a unique full name, a unique
    # email at a real provider and a real US address, from the reviewed vocabularies.
    role: Literal[
        "",
        "first_name",
        "last_name",
        "full_name",
        "email",
        "phone",
        "address1",
        "address2",
        "street_address",
        "city",
        "state",
        "zip",
        "country",
        "birth_date",
    ] = ""
    guidance: str = ""
    start: str = "2026-01-01"
    days: int = Field(default=365, ge=0, le=36500)

    @model_validator(mode="after")
    def complete(self):
        if self.min > self.max:
            raise ValueError("Generator minimum exceeds maximum")
        if self.kind == "choice" and not self.values:
            raise ValueError("Choice generator needs values")
        if self.weights and self.sampling == "coverage":
            raise ValueError("Weighted choice and balanced coverage cannot be combined")
        if (
            self.weights
            and self.kind == "choice"
            and (len(self.weights) != len(self.values) or any(w <= 0 for w in self.weights))
        ):
            raise ValueError("Choice weights must be positive and match the values")
        if self.weights and self.kind not in {"choice", "conditional"}:
            raise ValueError("Only choice and conditional generators take weights")
        if self.cases and self.kind != "conditional":
            raise ValueError("Only conditional generators take cases")
        if self.kind == "conditional":
            if not self.values or len(set(map(repr, self.values))) != len(self.values):
                raise ValueError("A conditional generator needs distinct values")
            if not self.inputs or len(self.inputs) > 5 or len(set(self.inputs)) != len(self.inputs):
                raise ValueError("A conditional generator needs one to five distinct inputs")
            if self.sampling != "frequency":
                raise ValueError("Conditional generators sample by weight, not coverage")
            for weights in [self.weights] + [case.weights for case in self.cases]:
                if (
                    len(weights) != len(self.values)
                    or any(w < 0 for w in weights)
                    or sum(weights) <= 0
                ):
                    raise ValueError(
                        "Conditional weights must match the values, be nonnegative "
                        "and have a positive total"
                    )
            if any(not set(case.when) <= set(self.inputs) for case in self.cases):
                raise ValueError("Conditional cases may only test the generator's inputs")
        if self.kind == "reference" and not (self.target_table and self.target_field):
            raise ValueError("Reference generator needs a target table and field")
        if self.inputs and self.kind not in DEPENDENT_KINDS:
            raise ValueError("Only derived and conditional generators take inputs")
        if self.kind == "derived" and (
            not self.inputs or (self.operation == "difference" and len(self.inputs) != 2)
        ):
            raise ValueError("Derived generators require inputs; difference requires exactly two")
        if self.kind == "derived" and self.operation == "format":
            used = {name for name, _ in TEMPLATE_FIELD.findall(self.template)}
            if not self.template or used != set(self.inputs):
                raise ValueError("A format template must use exactly its inputs as placeholders")
            if "{" in TEMPLATE_FIELD.sub("", self.template) or "}" in TEMPLATE_FIELD.sub(
                "", self.template
            ):
                raise ValueError("Format templates allow only {field} or {field|filter}")
        elif self.template:
            raise ValueError("Only format-derived generators take a template")
        if (self.kind == "pattern") != bool(self.pattern) or (
            self.pattern and not set(self.pattern) & set(PATTERN_CLASSES)
        ):
            raise ValueError("Pattern generators need a pattern with at least one # ? ! or %")
        if (self.kind == "person") != bool(self.role):
            raise ValueError("Person generators, and only they, take a role")
        if (self.jitter_days or self.noise or self.vary_digits) and self.kind != "sample":
            raise ValueError("Only sample generators jitter dates, add noise or vary digits")
        if self.width and not (self.kind == "sequence" and self.prefix):
            raise ValueError("Only prefixed sequences take a width")
        if self.kind == "lookup" and not (self.via and self.target_field):
            raise ValueError("Lookup generators need foreign-key hops and a target field")
        if self.via and self.kind != "lookup":
            raise ValueError("Only lookup generators follow foreign keys")
        if self.kind == "integer" and int(self.min) != self.min:
            raise ValueError("Integer bounds must be integers")
        if self.kind == "integer" and int(self.max) != self.max:
            raise ValueError("Integer bounds must be integers")
        return self


class GenerationGroup(Model):
    mode: Literal["model", "sample"] = "model"
    sampling: Literal["frequency", "coverage"] = "frequency"
    fields: list[str] = Field(min_length=1, max_length=100)
    guidance: str = ""
    axes: dict[str, list[str]] = Field(default_factory=dict)
    # Sample only seed rows whose field (value) equals this candidate's bound field (key),
    # for example the seed bill at the same list position.
    match: dict[str, str] = Field(default_factory=dict)
    # Also require the seed row's owner, identified by these owner-key fields, to have as
    # many children as this candidate's parent will have (whole-history templates).
    match_siblings: list[str] = Field(default_factory=list)
    # Move every ISO date and datetime in a sampled row by one shared offset of up to this
    # many days, so the row keeps its internal order without copying the seed's dates.
    jitter_days: int = Field(default=0, ge=0, le=3650)

    @model_validator(mode="after")
    def complete(self):
        if self.jitter_days and self.mode != "sample":
            raise ValueError("Only sample groups jitter dates")
        if self.match_siblings and (self.mode != "sample" or not self.match):
            raise ValueError("Sibling matching extends a matched sample group")
        if len(set(self.fields)) != len(self.fields):
            raise ValueError("Generation group fields must be distinct")
        if any(not values or len(values) != len(set(values)) for values in self.axes.values()):
            raise ValueError("Scenario axes need nonempty, distinct values")
        return self


class DiversityTarget(Model):
    fields: list[str] = Field(min_length=1)
    min_distinct: int = Field(default=1, ge=1)
    min_novel_fraction: float = Field(default=0, ge=0, le=1)
    max_share: float = Field(default=1, gt=0, le=1)
    unique: bool = False

    @model_validator(mode="after")
    def distinct_fields(self):
        if len(set(self.fields)) != len(self.fields):
            raise ValueError("Diversity target fields must be distinct")
        return self


class Entity(Model):
    table: str
    # None only for children whose count is one per referenced bundle row (count.each).
    target_count: int | None = Field(ge=0)
    generators: dict[str, Generator]
    # Values computed for each candidate and available to derived fields, never stored.
    context: dict[str, Generator] = Field(default_factory=dict)
    generation_groups: list[GenerationGroup] = Field(default_factory=list)
    diversity: list[DiversityTarget] = Field(default_factory=list)

    @model_validator(mode="after")
    def grouped_fields(self):
        values = self.generators | self.context
        if set(self.generators) & set(self.context):
            raise ValueError("Context names must differ from writable fields")
        for name, gen in self.context.items():
            if not name.isidentifier() or gen.kind not in CONTEXT_KINDS:
                raise ValueError(f"Context {name} must be an identifier with a computable kind")
        for field, gen in values.items():
            if gen.kind in DEPENDENT_KINDS and any(
                name not in values or name == field for name in gen.inputs
            ):
                raise ValueError(
                    f"{gen.kind.capitalize()} inputs must reference other fields in the same row"
                )
        pending = {field for field, gen in values.items() if gen.kind in DEPENDENT_KINDS}
        while pending:
            ready = {field for field in pending if not pending.intersection(values[field].inputs)}
            if not ready:
                raise ValueError("Cyclic derived field dependencies")
            pending -= ready
        grouped = [field for group in self.generation_groups for field in group.fields]
        expected = {field for field, gen in self.generators.items() if gen.kind == "model"}
        model_fields = {
            field
            for group in self.generation_groups
            if group.mode == "model"
            for field in group.fields
        }
        if len(grouped) != len(set(grouped)) or model_fields != expected:
            raise ValueError("Every model field must belong to exactly one generation group")
        for group in self.generation_groups:
            if any(
                field not in self.generators or self.generators[field].kind != group.mode
                for field in group.fields
            ):
                raise ValueError("Generation group fields must use the group's generator mode")
            if group.mode == "sample" and group.axes:
                raise ValueError("Scenario axes apply only to model generation groups")
            if group.match and (group.mode != "sample" or set(group.match) & set(group.fields)):
                raise ValueError("Group matches apply to sample groups and other bound fields")
        if any(
            field not in self.generators for target in self.diversity for field in target.fields
        ):
            raise ValueError("Diversity targets must use writable generator fields")
        return self


class ReviewedRelationship(Model):
    source: Literal["schema", "documented", "inferred", "manual"] = "manual"
    evidence: str = Field(min_length=1)
    confirmed: bool = False


class BasketAffinity(Model):
    field: str = Field(min_length=1)
    share: float = Field(gt=0, le=1)


class EligibleReference(ReviewedRelationship):
    id: str = Field(min_length=1)
    table: str
    target_table: str
    fields: dict[str, str] = Field(min_length=1)
    match: dict[str, str] = Field(default_factory=dict)
    # "bundle" draws only rows generated earlier in the same owned bundle.
    scope: Literal["all", "seed", "generated", "bundle"] = "all"
    # Each target is referenced by at most one row of this table.
    exclusive: bool = False
    # Baskets: rows that share these fields, such as the lines of one invoice, are one basket.
    basket_by: list[str] = Field(default_factory=list, max_length=5)
    # No target appears twice in one basket.
    distinct_in_basket: bool = False
    # In order, each affinity makes the next pick share the previous pick's value of a target
    # field with its probability, such as another track from the same album, else the same
    # genre.
    affinity: list[BasketAffinity] = Field(default_factory=list, max_length=5)
    # Zipf exponent over targets ranked by how often the seed references them, so a few
    # targets are popular; 0 picks uniformly.
    popularity: float = Field(default=0, ge=0, le=3)
    # Sort each basket's targets, as receipts list items in catalog order.
    sort_in_basket: bool = False

    @model_validator(mode="after")
    def basket(self):
        uses = self.distinct_in_basket or self.affinity or self.sort_in_basket
        if uses and not self.basket_by:
            raise ValueError(f"{self.id}: basket settings need basket_by")
        if self.sort_in_basket and self.match:
            raise ValueError(f"{self.id}: a sorted basket cannot also match other fields")
        return self


class ChildCount(Model):
    minimum: int = Field(ge=0, le=MAX_ADDED_ROWS)
    maximum: int = Field(ge=0, le=MAX_ADDED_ROWS)
    weights: dict[int, float] = Field(default_factory=dict)
    evidence: str = Field(min_length=1)
    # One child per row the named bundle-scope eligible reference can draw, each used once.
    each: str | None = None

    @model_validator(mode="after")
    def bounds(self):
        if self.minimum > self.maximum:
            raise ValueError("Child count minimum exceeds maximum")
        if self.each and self.weights:
            raise ValueError("A per-reference child count cannot also be weighted")
        if any(
            not self.minimum <= count <= self.maximum or weight <= 0
            for count, weight in self.weights.items()
        ):
            raise ValueError("Child count weights must be positive and within the bounds")
        return self


class ChildTotal(Model):
    field: str
    # Sum the product of these fields per child, with one rounding step after summing.
    factors: list[str] = Field(min_length=1)
    precision: int = Field(ge=0, le=12)
    rounding: Literal["half_up", "half_even", "down"]


class JoinedSlice(Model):
    parent_fields: list[str] = Field(default_factory=list)
    child_fields: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def fields(self):
        if not self.parent_fields and not self.child_fields:
            raise ValueError("A joined slice needs at least one field")
        return self


class OwnedChildren(ReviewedRelationship):
    id: str = Field(min_length=1)
    parent: str
    child: str
    fields: dict[str, str] = Field(min_length=1)
    copied_fields: dict[str, str] = Field(default_factory=dict)
    # Child field numbered 0, 1, ... in generation order within each new parent.
    position_field: str | None = None
    count: ChildCount
    totals: list[ChildTotal] = Field(default_factory=list)
    coverage: list[JoinedSlice] = Field(default_factory=list)


class Recipe(Model):
    version: Literal[1] = 1
    name: str = "Expansion recipe"
    backend: Literal["grok", "claude", "gateway"] = "gateway"
    seed: int = 0
    batch_size: int = Field(default=15, ge=1, le=100)
    model_attempts: int = Field(default=3, ge=1, le=10)
    max_attempts: int = Field(default=10, ge=1, le=100)
    unresolved_policy: Literal["block", "skip_inferred"] = "block"
    entities: list[Entity] = Field(min_length=1)
    rules: list[Rule] = Field(default_factory=list)
    eligible_references: list[EligibleReference] = Field(default_factory=list)
    owned_children: list[OwnedChildren] = Field(default_factory=list)
    mess_rate: float = Field(default=0, ge=0, le=1)
    mess_targets: list[str] = Field(default_factory=list)
    # Reviewed behavioral coverage; every behavior must pass for a build to publish.
    coverage: list[SqliteBehavior] = Field(default_factory=list)
    # Reviewed regularities planted in generated rows and kept out of agent-facing text.
    hidden_rules: list[HiddenRule] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique(self):
        for items in (
            [e.table for e in self.entities],
            [r.id for r in self.rules + self.eligible_references + self.owned_children],
            [b.id for b in self.coverage],
            [h.id for h in self.hidden_rules],
        ):
            if len(set(items)) != len(items):
                raise ValueError("Duplicate table or rule ID")
        planted = {f"{rule.table}.{rule.effect.field}" for rule in self.hidden_rules} | {
            f"{rule.table}.{clause.field}"
            for rule in self.hidden_rules
            for clause in rule.among + rule.when
            if not clause.via
        }
        if planted.intersection(self.mess_targets):
            raise ValueError("Mess targets cannot include fields that a hidden rule measures")
        return self
