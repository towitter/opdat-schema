"""Stage (iii): write an inferred structure in a target format."""

from opendata_schema.domain.ports import SchemaEmitter
from opendata_schema.emitters.json_schema import JsonSchemaEmitter
from opendata_schema.emitters.manifest import ManifestEmitter
from opendata_schema.emitters.pandera import PanderaEmitter
from opendata_schema.emitters.pydantic_code import PydanticCodeEmitter
from opendata_schema.emitters.table_schema import TableSchemaEmitter

EMITTERS: dict[str, SchemaEmitter] = {
    JsonSchemaEmitter.format_name: JsonSchemaEmitter(),
    TableSchemaEmitter.format_name: TableSchemaEmitter(),
    ManifestEmitter.format_name: ManifestEmitter(),
    PanderaEmitter.format_name: PanderaEmitter(),
    PydanticCodeEmitter.format_name: PydanticCodeEmitter(),
}
# Emitted file extension per format (the CLI names output files <stem>.<format>.<ext>).
EXTENSIONS: dict[str, str] = {
    "json-schema": "json",
    "table-schema": "json",
    "manifest": "json",
    "pandera": "py",
    "pydantic": "py",
}

__all__ = [
    "EMITTERS",
    "EXTENSIONS",
    "JsonSchemaEmitter",
    "ManifestEmitter",
    "PanderaEmitter",
    "PydanticCodeEmitter",
    "TableSchemaEmitter",
]
