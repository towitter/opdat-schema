import json
from datetime import UTC, datetime

from opendata_schema.domain.ports import SchemaEmitter
from opendata_schema.domain.source import SourceRef
from opendata_schema.domain.structure import FieldSpec, InferredStructure
from opendata_schema.emitters import EMITTERS, JsonSchemaEmitter, ManifestEmitter

STRUCTURE = InferredStructure(
    source=SourceRef(kind="wfs", endpoint="https://example.org/wfs", layer="ns:layer"),
    fields=(
        FieldSpec(name="id", type="integer", nullable=False, required=True, role="identifier"),
        FieldSpec(
            name="kind",
            type="string",
            nullable=True,
            required=False,
            role="category",
            enum=("a", "b"),
            description="Art",
        ),
        FieldSpec(name="when", type="datetime", nullable=True, required=False, role="timestamp"),
        FieldSpec(
            name="geom",
            type="json",
            nullable=True,
            required=False,
            role="geometry",
            declared_type="gml:PointPropertyType",
        ),
    ),
    primary_key_candidates=("id",),
    geometry_family="point",
    crs="EPSG:25833",
    is_projected=True,
    row_count_estimate=42,
    structure_fingerprint="abc",
    generated_at=datetime(2027, 1, 1, tzinfo=UTC),
    notes=("n",),
)


def test_json_schema_emitter():
    schema = json.loads(JsonSchemaEmitter().emit(STRUCTURE))
    assert schema["$schema"].endswith("2020-12/schema") and schema["title"] == "ns:layer"
    assert schema["properties"]["id"] == {"type": "integer"}
    assert schema["properties"]["kind"] == {
        "anyOf": [{"type": "string", "enum": ["a", "b"], "description": "Art"}, {"type": "null"}]
    }
    assert schema["properties"]["when"]["anyOf"][0] == {"type": "string", "format": "date-time"}
    assert schema["properties"]["geom"]["anyOf"][0] == {"$ref": "#/$defs/geometry"}
    assert schema["required"] == ["id"] and "geometry" in schema["$defs"]
    assert schema["x-opendata-schema"]["crs"] == "EPSG:25833"


def test_manifest_emitter():
    manifest = json.loads(ManifestEmitter().emit(STRUCTURE))
    assert manifest["opendata_schema_manifest"] == 1 and manifest["source"]["layer"] == "ns:layer"
    assert [f["name"] for f in manifest["fields"]] == ["id", "kind", "when", "geom"]
    assert (
        manifest["fields"][1]["enum"] == ["a", "b"]
        and manifest["fields"][3]["declared_type"] == "gml:PointPropertyType"
    )
    assert manifest["geometry"] == {"family": "point", "crs": "EPSG:25833", "is_projected": True}
    assert manifest["primary_key_candidates"] == ["id"] and manifest["row_count_estimate"] == 42
    assert manifest["generated_from"]["structure_fingerprint"] == "abc"


def test_registered_emitters_satisfy_the_protocol():
    assert {"json-schema", "manifest"} <= set(EMITTERS)
    assert all(isinstance(emitter, SchemaEmitter) for emitter in EMITTERS.values())
