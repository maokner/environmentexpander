"""Versioned recipes shared by the editor, model adapter, and CLI."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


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


class Generator(Model):
    kind: Literal[
        "sequence", "integer", "number", "choice", "sample", "reference", "text", "date"
    ] = "sample"
    min: float = 0
    max: float = 100
    values: list[str | int | float | None] = Field(default_factory=list)
    prefix: str = ""
    target_table: str | None = None
    target_field: str | None = None
    guidance: str = ""
    start: str = "2026-01-01"
    days: int = Field(default=365, ge=0, le=36500)

    @model_validator(mode="after")
    def complete(self):
        if self.min > self.max:
            raise ValueError("Generator minimum exceeds maximum")
        if self.kind == "choice" and not self.values:
            raise ValueError("Choice generator needs values")
        if self.kind == "reference" and not (self.target_table and self.target_field):
            raise ValueError("Reference generator needs a target table and field")
        if self.kind == "integer" and int(self.min) != self.min:
            raise ValueError("Integer bounds must be integers")
        if self.kind == "integer" and int(self.max) != self.max:
            raise ValueError("Integer bounds must be integers")
        return self


class Entity(Model):
    table: str
    target_count: int = Field(ge=0, le=100000)
    generators: dict[str, Generator]


class Recipe(Model):
    version: Literal[1] = 1
    name: str = "Expansion recipe"
    backend: Literal["grok", "claude", "gateway"] = "grok"
    seed: int = 0
    batch_size: int = Field(default=15, ge=1, le=100)
    max_attempts: int = Field(default=10, ge=1, le=100)
    unresolved_policy: Literal["block", "skip_inferred"] = "block"
    entities: list[Entity] = Field(min_length=1)
    rules: list[Rule] = Field(default_factory=list)
    mess_rate: float = Field(default=0, ge=0, le=1)
    mess_targets: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique(self):
        for items in ([e.table for e in self.entities], [r.id for r in self.rules]):
            if len(set(items)) != len(items):
                raise ValueError("Duplicate table or rule ID")
        return self
