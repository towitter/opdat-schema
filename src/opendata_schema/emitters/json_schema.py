"""JSON Schema (draft 2020-12) for one record of the dataset."""

import json
from typing import Any

from opendata_schema.domain.structure import FieldSpec, InferredStructure

_TYPES: dict[str, dict[str, Any]] = {
    "integer": {"type": "integer"},
    "number": {"type": "number"},
    "boolean": {"type": "boolean"},
    "date": {"type": "string", "format": "date"},
    "datetime": {"type": "string", "format": "date-time"},
    "string": {"type": "string"},
    "json": {},
    "null": {"type": "null"},
}
GEOMETRY_DEF: dict[str, Any] = {
    "type": "object",
    "description": "GeoJSON geometry",
    "properties": {
        "type": {
            "type": "string",
            "enum": [
                "Point",
                "MultiPoint",
                "LineString",
                "MultiLineString",
                "Polygon",
                "MultiPolygon",
                "GeometryCollection",
            ],
        },
        "coordinates": {"type": "array"},
    },
    "required": ["type"],
}


def _property(field: FieldSpec) -> dict[str, Any]:
    if field.role == "geometry":
        schema: dict[str, Any] = {"$ref": "#/$defs/geometry"}
    else:
        schema = dict(_TYPES[field.type])
        if field.enum and field.role == "category":
            schema["enum"] = list(field.enum)
    if field.description:
        schema["description"] = field.description
    if field.nullable and field.type != "null":
        schema = {"anyOf": [schema, {"type": "null"}]}
    return schema


class JsonSchemaEmitter:
    format_name = "json-schema"

    def emit(self, structure: InferredStructure) -> str:
        title = structure.source.layer or structure.source.endpoint
        schema: dict[str, Any] = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "title": title,
            "description": f"One record of {structure.source.kind} source {structure.source.endpoint}",
            "type": "object",
            "properties": {field.name: _property(field) for field in structure.fields},
            "required": [field.name for field in structure.fields if field.required],
            "additionalProperties": True,
            "x-opendata-schema": {
                "crs": structure.crs,
                "geometry_family": structure.geometry_family,
                "primary_key_candidates": list(structure.primary_key_candidates),
                "structure_fingerprint": structure.structure_fingerprint,
            },
        }
        if any(field.role == "geometry" for field in structure.fields):
            schema["$defs"] = {"geometry": GEOMETRY_DEF}
        return json.dumps(schema, indent=2, ensure_ascii=False)
