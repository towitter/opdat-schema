from datetime import UTC, datetime

import pytest

from opendata_schema.core.crs import is_projected, normalise_crs
from opendata_schema.core.drift import diff
from opendata_schema.domain.source import SourceRef
from opendata_schema.domain.structure import FieldSpec, InferredStructure

SOURCE = SourceRef(kind="wfs", endpoint="https://example.org/wfs", layer="ns:layer")


def field(name, type="string", *, nullable=False, required=True, role="text", enum=None, description=None):
    return FieldSpec(
        name=name, type=type, nullable=nullable, required=required, role=role, enum=enum, description=description
    )


def structure(fields, crs="EPSG:25833", family="point", rows=1000):
    return InferredStructure(
        source=SOURCE,
        fields=tuple(fields),
        primary_key_candidates=(),
        geometry_family=family,
        crs=crs,
        is_projected=True,
        row_count_estimate=rows,
        structure_fingerprint="x",
        generated_at=datetime.now(UTC),
    )


def kinds(result):
    return {(change.kind, change.severity) for change in result.changes}


def test_identical_structures_have_no_changes():
    base = structure([field("a"), field("b", "integer")])
    assert diff(base, base).changes == () and diff(base, base).severity == "none"


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        ([field("a"), field("b")], [field("a")], ("field_removed", "breaking")),
        ([field("a")], [field("a"), field("b")], ("field_added", "info")),
        ([field("a", "integer")], [field("a", "number")], ("type_widened", "info")),
        ([field("a", "string")], [field("a", "integer")], ("type_changed", "breaking")),
        ([field("a", "null")], [field("a", "integer")], ("type_resolved", "info")),
        ([field("a", "integer")], [field("a", "null")], ("type_lost", "warning")),
        ([field("a", required=True)], [field("a", required=False)], ("required_dropped", "warning")),
        ([field("a", required=False)], [field("a", required=True)], ("required_added", "info")),
        ([field("a", nullable=False)], [field("a", nullable=True)], ("nullable_added", "warning")),
        ([field("a", role="text")], [field("a", role="category")], ("role_changed", "info")),
        ([field("a", enum=("x", "y"))], [field("a", enum=("x",))], ("enum_removed", "warning")),
        ([field("a", enum=("x",))], [field("a", enum=("x", "y"))], ("enum_added", "info")),
        ([field("a", description="old")], [field("a", description="new")], ("description_changed", "info")),
        ([field("a"), field("b")], [field("b"), field("a")], ("field_order_changed", "info")),
    ],
)
def test_field_changes_are_classified(before, after, expected):
    result = diff(structure(before), structure(after))
    assert expected in kinds(result)
    assert result.severity == expected[1]


def test_crs_and_geometry_and_row_count_changes():
    base = structure([field("a")])
    same_crs_other_notation = structure([field("a")], crs="urn:ogc:def:crs:EPSG::25833")
    assert diff(base, same_crs_other_notation).changes == ()
    assert ("crs_changed", "breaking") in kinds(diff(base, structure([field("a")], crs="EPSG:4326")))
    assert ("crs_lost", "warning") in kinds(diff(base, structure([field("a")], crs=None)))
    assert ("crs_detected", "info") in kinds(diff(structure([field("a")], crs=None), base))
    assert ("geometry_changed", "breaking") in kinds(diff(base, structure([field("a")], family="polygon")))
    assert ("geometry_changed", "warning") in kinds(diff(base, structure([field("a")], family="none")))
    assert ("row_count_changed", "warning") in kinds(diff(base, structure([field("a")], rows=100)))
    assert diff(base, structure([field("a")], rows=1400)).changes == ()


def test_crs_normalisation_and_projection():
    assert normalise_crs("urn:ogc:def:crs:EPSG::25833") == "EPSG:25833"
    assert normalise_crs("urn:ogc:def:crs:EPSG:6.9:4326") == "EPSG:4326"
    assert normalise_crs("http://www.opengis.net/def/crs/EPSG/0/3857") == "EPSG:3857"
    assert normalise_crs("epsg:25833") == "EPSG:25833" and normalise_crs("25833") == "EPSG:25833"
    assert normalise_crs("urn:ogc:def:crs:OGC:1.3:CRS84") == "OGC:CRS84"
    assert normalise_crs("  ") is None and normalise_crs("ESRI:102100") == "ESRI:102100"
    assert is_projected("EPSG:25833") is True and is_projected("EPSG:4326") is False
    assert is_projected("OGC:CRS84") is False and is_projected(None) is None
