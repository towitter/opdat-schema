"""Stage (ii): turn a profile (and a declared schema, when the source offers one) into a typed structure.

Rules, in order of precedence:
1. A declared schema (DescribeFeatureType, CSV header types, ...) wins for type, nullability and description.
2. Observed facts fill the rest: roles, enums, identifiers, geometry family and CRS.
The structure fingerprint covers only structural facts, never sample statistics.
"""

import re
from collections.abc import Sequence
from datetime import UTC, datetime

from opendata_schema.core.crs import is_projected, normalise_crs
from opendata_schema.domain.base import fingerprint
from opendata_schema.domain.profile import ColumnProfile, DatasetProfile, ValueType
from opendata_schema.domain.structure import FieldSpec, InferredStructure, Role

CATEGORY_MIN_DISTINCT = 20
CATEGORY_SHARE = 0.01
_IDENTIFIER_NAME = re.compile(r"(^|_)(id|fid|key|uid|guid|nr|no)$|(^|_)id_|^id|_id$|^gml_id$|id$", re.IGNORECASE)

XSD_TYPES: dict[str, ValueType] = {
    "int": "integer",
    "integer": "integer",
    "long": "integer",
    "short": "integer",
    "byte": "integer",
    "unsignedint": "integer",
    "unsignedlong": "integer",
    "unsignedshort": "integer",
    "nonnegativeinteger": "integer",
    "positiveinteger": "integer",
    "double": "number",
    "float": "number",
    "decimal": "number",
    "boolean": "boolean",
    "date": "date",
    "datetime": "datetime",
    "string": "string",
    "anyuri": "string",
}


def value_type_from_xsd(xsd_type: str) -> ValueType | None:
    """``xsd:double`` → ``number``; geometry property types → ``None`` (handled as geometry)."""
    local = xsd_type.split(":")[-1].lower()
    return XSD_TYPES.get(local)


def looks_like_identifier(name: str) -> bool:
    return bool(_IDENTIFIER_NAME.search(name))


def _role(column: ColumnProfile, spec_type: ValueType, declared: FieldSpec | None, row_count: int) -> Role:
    if declared is not None and declared.role != "text":
        return declared.role  # a connector that declares a role knows better than a sample
    if spec_type in {"date", "datetime"}:
        return "timestamp"
    if spec_type == "json":
        return "json"
    non_null = row_count - column.null_count
    unique = non_null >= 2 and column.distinct_count == non_null and not column.distinct_capped
    if spec_type == "integer" and unique and looks_like_identifier(column.name):
        return "identifier"
    if spec_type == "string" and unique and ("uuid" in column.patterns or looks_like_identifier(column.name)):
        return "identifier"
    if spec_type in {"integer", "number"}:
        return "measure"
    if spec_type == "boolean":
        return "category"
    repeated = column.distinct_count < non_null
    if (
        spec_type == "string"
        and repeated
        and column.distinct_count <= max(CATEGORY_MIN_DISTINCT, CATEGORY_SHARE * row_count)
    ):
        return "category"
    return "text"


def observed_type(column: ColumnProfile) -> ValueType:
    """Promote numeric text to numbers, except codes with leading zeros (postcodes, keys)."""
    if (
        column.inferred_type == "string"
        and "numeric_string" in column.patterns
        and "leading_zeros" not in column.patterns
    ):
        return (
            "integer"
            if all("." not in value for value in column.sample_distinct_values or column.sample_values)
            else "number"
        )
    return column.inferred_type


def _field(column: ColumnProfile, declared: FieldSpec | None, profile: DatasetProfile) -> FieldSpec:
    if declared is not None:
        spec_type = declared.type
        nullable, required = declared.nullable, declared.required
        description, declared_type = declared.description, declared.declared_type
    else:
        spec_type = observed_type(column)
        nullable = column.null_count > 0 or profile.sampled
        required = not profile.sampled and column.null_count == 0
        description, declared_type = None, None
    role = _role(column, spec_type, declared, profile.row_count)
    enum = None
    if role == "category" and column.sample_distinct_values and not column.distinct_capped:
        enum = column.sample_distinct_values
    return FieldSpec(
        name=column.name,
        type=spec_type,
        nullable=nullable,
        required=required,
        role=role,
        declared_type=declared_type,
        description=description,
        enum=enum,
    )


def structure_fingerprint(fields: Sequence[FieldSpec], crs: str | None, geometry_family: str) -> str:
    payload = {
        "fields": sorted((field.name, field.type, field.nullable, field.required, field.role) for field in fields),
        "crs": crs,
        "geometry_family": geometry_family,
    }
    return fingerprint(payload)


def analyze(profile: DatasetProfile, declared: Sequence[FieldSpec] | None = None) -> InferredStructure:
    declared_by_name = {spec.name: spec for spec in declared or ()}
    observed = {column.name: column for column in profile.columns}
    notes: list[str] = []

    fields: list[FieldSpec] = []
    ordered_names = [spec.name for spec in declared or ()] + [name for name in observed if name not in declared_by_name]
    for name in ordered_names:
        column = observed.get(name)
        spec = declared_by_name.get(name)
        if column is None and spec is not None:
            if spec.role == "geometry":
                fields.append(spec)
            else:
                fields.append(spec.model_copy(update={"nullable": True}))
                notes.append(f"Declared field {name!r} was absent from the sample")
            continue
        if column is not None:
            fields.append(_field(column, spec, profile))

    spatial = profile.spatial
    if spatial is not None and not any(field.role == "geometry" for field in fields):
        fields.append(
            FieldSpec(
                name=spatial.geometry_column,
                type="json",
                nullable=spatial.empty_ratio > 0,
                required=spatial.empty_ratio == 0 and not profile.sampled,
                role="geometry",
                declared_type=None,
                description=None,
            )
        )

    crs = normalise_crs(spatial.crs) if spatial is not None else None
    projected = is_projected(crs) if spatial is not None else None
    family = spatial.geometry_family if spatial is not None else "none"
    if spatial is not None and projected is False:
        notes.append("CRS is geographic; reproject to a projected CRS for metric analysis")
    if spatial is not None and spatial.coordinate_plausibility == "mismatch":
        notes.append("Coordinate magnitudes do not match the declared CRS")

    return InferredStructure(
        source=profile.source,
        fields=tuple(fields),
        primary_key_candidates=tuple(field.name for field in fields if field.role == "identifier"),
        geometry_family=family,
        crs=crs,
        is_projected=projected,
        row_count_estimate=profile.total_count if profile.total_count is not None else profile.row_count,
        structure_fingerprint=structure_fingerprint(fields, crs, family),
        generated_at=datetime.now(UTC),
        notes=tuple(notes),
    )
