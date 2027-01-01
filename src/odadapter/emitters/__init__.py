"""Stage (iii): write an inferred structure in a target format."""

from odadapter.domain.ports import SchemaEmitter
from odadapter.emitters.json_schema import JsonSchemaEmitter
from odadapter.emitters.manifest import ManifestEmitter

EMITTERS: dict[str, SchemaEmitter] = {
    JsonSchemaEmitter.format_name: JsonSchemaEmitter(),
    ManifestEmitter.format_name: ManifestEmitter(),
}

__all__ = ["EMITTERS", "JsonSchemaEmitter", "ManifestEmitter"]
