"""Stage (ii): the typed structure inferred from a profile, and differences between structures."""

from datetime import datetime
from typing import Literal

from opendata_schema.domain.base import SCHEMA_VERSION, Model
from opendata_schema.domain.profile import GeometryFamily, ValueType
from opendata_schema.domain.source import SourceRef

Role = Literal["identifier", "measure", "category", "text", "timestamp", "geometry", "json"]
Severity = Literal["none", "info", "warning", "breaking"]
SEVERITY_ORDER: dict[Severity, int] = {"none": 0, "info": 1, "warning": 2, "breaking": 3}


class FieldSpec(Model):
    name: str
    type: ValueType
    nullable: bool
    required: bool
    role: Role
    declared_type: str | None = None
    description: str | None = None
    enum: tuple[str, ...] | None = None


class InferredStructure(Model):
    schema_version: int = SCHEMA_VERSION
    source: SourceRef
    fields: tuple[FieldSpec, ...]
    primary_key_candidates: tuple[str, ...]
    geometry_family: GeometryFamily
    crs: str | None
    is_projected: bool | None
    row_count_estimate: int | None
    structure_fingerprint: str
    generated_at: datetime
    notes: tuple[str, ...] = ()

    def field(self, name: str) -> FieldSpec:
        for spec in self.fields:
            if spec.name == name:
                return spec
        raise KeyError(name)


class Change(Model):
    kind: str
    severity: Severity
    message: str
    field: str | None = None
    before: str | None = None
    after: str | None = None


class SchemaDiff(Model):
    baseline_fingerprint: str
    current_fingerprint: str
    changes: tuple[Change, ...]

    @property
    def severity(self) -> Severity:
        worst: Severity = "none"
        for change in self.changes:
            if SEVERITY_ORDER[change.severity] > SEVERITY_ORDER[worst]:
                worst = change.severity
        return worst

    @property
    def breaking(self) -> bool:
        return self.severity == "breaking"

    def changes_of(self, severity: Severity) -> tuple[Change, ...]:
        return tuple(change for change in self.changes if change.severity == severity)
