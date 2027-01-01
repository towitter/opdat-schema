import json
from datetime import UTC, datetime

import pandas as pd
import pytest
from pandera.errors import SchemaError
from pydantic import ValidationError

from opendata_schema.domain.ports import SchemaEmitter
from opendata_schema.domain.source import SourceRef
from opendata_schema.domain.structure import FieldSpec, InferredStructure
from opendata_schema.emitters import EMITTERS, EXTENSIONS, PanderaEmitter, PydanticCodeEmitter, TableSchemaEmitter
from opendata_schema.emitters.pydantic_code import attribute_name, class_name

STRUCTURE = InferredStructure(
    source=SourceRef(kind="wfs", endpoint="https://example.org/wfs", layer="ua_stratlaerm_2022:aa_fp_gesamt2022"),
    fields=(
        FieldSpec(name="importid", type="integer", nullable=False, required=True, role="identifier", description="Key"),
        FieldSpec(name="str-den", type="number", nullable=True, required=False, role="measure", description="L_DEN"),
        FieldSpec(name="kind", type="string", nullable=True, required=False, role="category", enum=("a", "b")),
        FieldSpec(name="class", type="string", nullable=False, required=True, role="text"),
        FieldSpec(name="when", type="datetime", nullable=True, required=False, role="timestamp"),
        FieldSpec(name="geom", type="json", nullable=True, required=False, role="geometry"),
    ),
    primary_key_candidates=("importid",),
    geometry_family="point",
    crs="EPSG:25833",
    is_projected=True,
    row_count_estimate=3,
    structure_fingerprint="fp",
    generated_at=datetime(2027, 1, 1, tzinfo=UTC),
)


def test_registry_lists_every_emitter_with_an_extension():
    assert set(EMITTERS) == {"json-schema", "table-schema", "manifest", "pandera", "pydantic"}
    assert set(EXTENSIONS) == set(EMITTERS)
    assert all(isinstance(emitter, SchemaEmitter) for emitter in EMITTERS.values())


def test_table_schema_emitter():
    schema = json.loads(TableSchemaEmitter().emit(STRUCTURE))
    fields = {field["name"]: field for field in schema["fields"]}
    assert schema["$schema"].endswith("table-schema.json") and schema["primaryKey"] == "importid"
    assert fields["importid"] == {
        "name": "importid",
        "type": "integer",
        "description": "Key",
        "constraints": {"required": True, "unique": True},
    }
    assert fields["kind"]["constraints"] == {"enum": ["a", "b"]} and fields["when"]["type"] == "datetime"
    assert fields["geom"]["type"] == "geojson" and "constraints" not in fields["str-den"]
    assert "" in schema["missingValues"] and "NaN" in schema["missingValues"]


def test_pandera_emitter_source_and_live_schema():
    source = PanderaEmitter().emit(STRUCTURE)
    assert (
        "pa.DataFrameSchema(" in source
        and "'importid': pa.Column('int64', nullable=False, required=True, unique=True" in source
    )
    assert "checks=pa.Check.isin(['a', 'b'])" in source and "'str-den': pa.Column('float64', nullable=True" in source

    schema = PanderaEmitter().build(STRUCTURE)
    frame = pd.DataFrame(
        {
            "importid": [1, 2],
            "str-den": [50.5, None],
            "kind": ["a", "b"],
            "class": ["x", "y"],
            "when": ["2024-01-01", "2024-01-02"],
            "geom": [None, None],
        }
    )
    validated = schema.validate(frame)
    assert list(validated["importid"]) == [1, 2]
    with pytest.raises(SchemaError):
        schema.validate(frame.assign(kind=["a", "zzz"]))


def test_pydantic_emitter_source_and_live_model():
    source = PydanticCodeEmitter().emit(STRUCTURE)
    assert "class AaFpGesamt2022Record(BaseModel):" in source
    assert "    importid: int = Field(description='Key')" in source
    assert "    str_den: float | None = Field(default=None, alias='str-den', description='L_DEN')" in source
    assert "    kind: Literal['a', 'b'] | None = Field(default=None)" in source
    assert "    class_: str = Field(alias='class')" in source
    assert "    geom: dict[str, Any] | None = Field(default=None)" in source

    model = PydanticCodeEmitter().build(STRUCTURE)
    record = model.model_validate({"importid": 7, "str-den": 51.0, "kind": "a", "class": "x", "extra": 1})
    assert record.importid == 7 and record.str_den == 51.0 and record.class_ == "x" and record.when is None
    with pytest.raises(ValidationError):
        model.model_validate({"importid": "not a number", "class": "x"})
    assert class_name(STRUCTURE) == "AaFpGesamt2022Record"
    assert attribute_name("class") == "class_" and attribute_name("1abc") == "field_1abc"
    assert attribute_name("model_x") == "model_x_"
