import pytest

from opdat_schema import check, integrate, load_structure, save_structure
from opdat_schema.connectors import (
    GtfsDeparturesConnector,
    JoinedConnector,
    OverpassConnector,
    RasterConnector,
    TabularConnector,
    TagRule,
    WfsConnector,
)
from opdat_schema.domain.errors import SchemaDriftError
from opdat_schema.domain.ports import SourceConnector
from opdat_schema.domain.structure import FieldSpec
from opdat_schema.pipeline import format_diff
from opdat_schema.testing import InMemoryConnector
from tests.conftest import FIXTURES

ROWS = [{"id": i, "kind": "ab"[i % 2], "value": i * 0.5} for i in range(20)]
GEOMETRIES = [{"type": "Point", "coordinates": [383400.0 + i, 5818700.0]} for i in range(20)]


@pytest.mark.parametrize(
    "connector",
    [
        WfsConnector("https://example.org/wfs", "ns:layer"),
        OverpassConnector("https://overpass.example", 'area["name"="X"]', {"cafe": [TagRule({"amenity": "cafe"})]}),
        TabularConnector(FIXTURES / "decimal_comma.csv"),
        InMemoryConnector(ROWS),
        GtfsDeparturesConnector("https://transit.example/gtfs.zip"),
        RasterConnector("https://geo.example/model.zip"),
        JoinedConnector(InMemoryConnector(ROWS), TabularConnector(FIXTURES / "decimal_comma.csv"), on=("id", "id")),
    ],
)
def test_connectors_satisfy_the_protocol(connector):
    assert isinstance(connector, SourceConnector)
    assert connector.source.kind in {"wfs", "overpass", "tabular", "memory", "gtfs", "join", "raster"}
    assert isinstance(connector.raw_format, str)


def test_integrate_runs_every_stage_and_times_it(tmp_path):
    declared = [
        FieldSpec(name="id", type="integer", nullable=False, required=True, role="identifier", description="key")
    ]
    connector = InMemoryConnector(ROWS, declared=declared, geometries=GEOMETRIES, crs="EPSG:25833")

    result = integrate(connector, sample_limit=10)

    assert [stage.stage for stage in result.report.stages] == ["discover", "declared", "sample", "profile", "analyze"]
    assert result.report.stage("sample").rows == 10 and result.report.total_seconds >= 0
    assert result.profile.sampled and result.profile.total_count == 20
    assert result.structure.field("id").description == "key" and result.structure.crs == "EPSG:25833"
    assert result.structure.geometry_family == "point" and result.diff is None
    assert check(result) is result

    baseline = save_structure(result.structure, tmp_path / "baseline.json")
    assert load_structure(baseline) == result.structure

    drifted = InMemoryConnector([{"id": i, "kind": "a"} for i in range(20)], declared=declared)
    again = integrate(drifted, baseline)
    assert again.diff is not None and again.breaking
    assert again.report.stage("diff").note == "breaking"
    with pytest.raises(SchemaDriftError) as raised:
        check(again)
    assert "value: field removed" in str(raised.value) and raised.value.diff is again.diff
    assert check(again, strict=False) is again
    assert "[breaking]" in format_diff(again.diff)
