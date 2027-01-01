"""A source manifest: everything a consumer needs to declare the dataset on its side."""

import json

from opendata_schema.domain.structure import InferredStructure


class ManifestEmitter:
    format_name = "manifest"

    def emit(self, structure: InferredStructure) -> str:
        manifest = {
            "opendata_schema_manifest": 1,
            "source": structure.source.model_dump(mode="json"),
            "fields": [
                {
                    "name": field.name,
                    "type": field.type,
                    "nullable": field.nullable,
                    "required": field.required,
                    "role": field.role,
                    "declared_type": field.declared_type,
                    "description": field.description,
                    "enum": list(field.enum) if field.enum else None,
                }
                for field in structure.fields
            ],
            "geometry": {
                "family": structure.geometry_family,
                "crs": structure.crs,
                "is_projected": structure.is_projected,
            },
            "primary_key_candidates": list(structure.primary_key_candidates),
            "row_count_estimate": structure.row_count_estimate,
            "license": None,
            "notes": list(structure.notes),
            "generated_from": {
                "structure_fingerprint": structure.structure_fingerprint,
                "generated_at": structure.generated_at.isoformat(),
            },
        }
        return json.dumps(manifest, indent=2, ensure_ascii=False)
