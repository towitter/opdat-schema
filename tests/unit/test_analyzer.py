from opendata_schema.core.analyzer import analyze, looks_like_identifier, value_type_from_xsd
from opendata_schema.core.profiler import profile
from opendata_schema.domain.source import RawDataset, SourceRef
from opendata_schema.domain.structure import FieldSpec

SOURCE = SourceRef(kind="memory", endpoint="memory://")


def _profile(rows, **kwargs):
    return profile(RawDataset(source=SOURCE, rows=rows, sampled=False, **kwargs))


def test_roles_enums_and_keys_from_observation():
    rows = [
        {
            "importid": i,
            "name": f"Place {i}",
            "kind": ["a", "b"][i % 2],
            "when": f"2024-01-0{i % 9 + 1}",
            "v": i * 1.5,
        }
        for i in range(30)
    ]
    structure = analyze(_profile(rows))

    by_name = {field.name: field for field in structure.fields}
    assert by_name["importid"].role == "identifier" and structure.primary_key_candidates == ("importid",)
    assert by_name["name"].role == "text"
    assert by_name["kind"].role == "category" and by_name["kind"].enum == ("a", "b")
    assert by_name["when"].role == "timestamp" and by_name["when"].type == "date"
    assert by_name["v"].role == "measure"
    assert all(field.required and not field.nullable for field in structure.fields)
    assert structure.geometry_family == "none" and structure.crs is None


def test_declared_schema_wins_and_absent_declared_fields_are_noted():
    declared = [
        FieldSpec(
            name="v",
            type="number",
            nullable=True,
            required=False,
            role="text",
            declared_type="xsd:double",
            description="Lärm",
        ),
        FieldSpec(name="missing", type="string", nullable=False, required=True, role="text"),
        FieldSpec(
            name="geom",
            type="json",
            nullable=True,
            required=False,
            role="geometry",
            declared_type="gml:PointPropertyType",
        ),
    ]
    sampled = RawDataset(source=SOURCE, rows=[{"v": 1}, {"v": 2}], sampled=True, total_count=1000)
    structure = analyze(profile(sampled), declared)

    v = structure.field("v")
    assert v.type == "number" and v.nullable and not v.required and v.description == "Lärm"
    assert v.role == "measure"
    assert structure.field("missing").nullable is True
    assert structure.field("geom").role == "geometry"
    assert structure.row_count_estimate == 1000
    assert any("missing" in note for note in structure.notes)


def test_sampled_datasets_cannot_prove_required():
    sampled = RawDataset(source=SOURCE, rows=[{"a": 1}], sampled=True)
    field = analyze(profile(sampled)).field("a")
    assert field.nullable and not field.required


def test_geometry_is_synthesised_from_the_spatial_profile_and_geographic_crs_is_noted():
    rows = [{"a": 1}]
    geometries = [{"type": "Point", "coordinates": [13.4, 52.5]}]
    structure = analyze(_profile(rows, geometries=geometries, crs="EPSG:4326", geometry_column="geometry"))
    assert structure.field("geometry").role == "geometry"
    assert structure.geometry_family == "point" and structure.is_projected is False
    assert any("projected" in note for note in structure.notes)


def test_structure_fingerprint_ignores_sample_statistics_and_field_order():
    first = analyze(_profile([{"a": 1, "b": "x"}, {"a": 2, "b": "y"}]))
    second = analyze(_profile([{"b": "p", "a": 200}, {"b": "q", "a": 300}], columns=("b", "a")))
    assert first.structure_fingerprint == second.structure_fingerprint
    third = analyze(_profile([{"a": 1.5, "b": "x"}]))
    assert third.structure_fingerprint != first.structure_fingerprint


def test_helpers():
    assert value_type_from_xsd("xsd:double") == "number" and value_type_from_xsd("xsd:int") == "integer"
    assert value_type_from_xsd("gml:PointPropertyType") is None
    assert looks_like_identifier("importid") and looks_like_identifier("gml_id") and not looks_like_identifier("width")


def test_numeric_strings_are_promoted_but_codes_with_leading_zeros_stay_text():
    rows = [{"id": "1", "price": "1.5", "postcode": "01067"}, {"id": "2", "price": "2.0", "postcode": "10115"}]
    structure = analyze(_profile(rows))
    assert structure.field("id").type == "integer" and structure.field("id").role == "identifier"
    assert structure.field("price").type == "number" and structure.field("price").role == "measure"
    assert structure.field("postcode").type == "string" and structure.field("postcode").role == "text"


def test_declared_roles_take_precedence_over_observation():
    declared = [FieldSpec(name="osm_id", type="integer", nullable=False, required=True, role="identifier")]
    structure = analyze(_profile([{"osm_id": 1}, {"osm_id": 1}]), declared)
    assert structure.field("osm_id").role == "identifier" and structure.primary_key_candidates == ("osm_id",)
