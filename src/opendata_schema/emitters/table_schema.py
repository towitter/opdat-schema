"""Frictionless Table Schema (v1) for one record, without depending on the frictionless library."""

import json
from typing import Any

from opendata_schema.domain.structure import FieldSpec, InferredStructure

TABLE_SCHEMA_URL = "https://specs.frictionlessdata.io/schemas/table-schema.json"
_TYPES: dict[str, str] = {
    "integer": "integer",
    "number": "number",
    "boolean": "boolean",
    "date": "date",
    "datetime": "datetime",
    "string": "string",
    "json": "object",
    "null": "any",
}
# The strings the profiler treats as null; declared so validators agree with the inference.
MISSING_VALUES = ["", "NaN", "nan", "NULL", "null", "None", "none"]


def _field(field: FieldSpec) -> dict[str, Any]:
    entry: dict[str, Any] = {"name": field.name, "type": "geojson" if field.role == "geometry" else _TYPES[field.type]}
    if field.description:
        entry["description"] = field.description
    constraints: dict[str, Any] = {}
    if field.required:
        constraints["required"] = True
    if field.enum and field.role == "category":
        constraints["enum"] = list(field.enum)
    if field.role == "identifier":
        constraints["unique"] = True
    if constraints:
        entry["constraints"] = constraints
    return entry


class TableSchemaEmitter:
    format_name = "table-schema"

    def emit(self, structure: InferredStructure) -> str:
        schema: dict[str, Any] = {
            "$schema": TABLE_SCHEMA_URL,
            "fields": [_field(field) for field in structure.fields],
            "missingValues": MISSING_VALUES,
        }
        keys = list(structure.primary_key_candidates)
        if len(keys) == 1:
            schema["primaryKey"] = keys[0]
        elif keys:
            schema["primaryKey"] = keys
        return json.dumps(schema, indent=2, ensure_ascii=False)
