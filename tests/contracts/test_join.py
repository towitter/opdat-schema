import pytest

from opdat_schema import check, integrate
from opdat_schema.connectors import JoinedConnector, TabularConnector
from opdat_schema.domain.errors import DiscoveryError
from opdat_schema.domain.ports import SourceConnector
from opdat_schema.domain.structure import FieldSpec
from opdat_schema.geo import read_frames
from opdat_schema.testing import InMemoryConnector


def _square(x):
    return {"type": "Polygon", "coordinates": [[[x, 0], [x + 1, 0], [x + 1, 1], [x, 1], [x, 0]]]}


AREAS = [{"area_id": "011001", "name": "A"}, {"area_id": "011002", "name": "B"}, {"area_id": "011003", "name": "C"}]
DECLARED = [FieldSpec(name="area_id", type="string", nullable=False, required=True, role="identifier", description="k")]
TABLE = "key;rate;label\n011001;1,5;low\n 011002 ;2,5;high\n010000;9,9;district total\n;0,0;blank key\n"


def _areas():
    return InMemoryConnector(AREAS, declared=DECLARED, geometries=[_square(i) for i in range(3)], crs="EPSG:25833")


def _table(tmp_path, text=TABLE, **options):
    path = tmp_path / "rates.csv"
    path.write_text(text, encoding="utf-8")
    return TabularConnector(path, decimal=",", **options)


def test_left_join_keeps_every_feature_and_drops_unmatched_table_rows(tmp_path):
    connector = JoinedConnector(_areas(), _table(tmp_path), on=("area_id", "key"))

    assert isinstance(connector, SourceConnector) and connector.raw_format == "joined"
    assert connector.source.kind == "join" and "left join on area_id = key" in (connector.source.query or "")
    assert connector.declared() == DECLARED and "joined with" in connector.discover().notes[-1]

    sample = connector.fetch_sample()
    assert sample.columns == ("area_id", "name", "rate", "label") and sample.crs == "EPSG:25833"
    assert sample.rows == [
        {"area_id": "011001", "name": "A", "rate": 1.5, "label": "low"},
        {"area_id": "011002", "name": "B", "rate": 2.5, "label": "high"},
        {"area_id": "011003", "name": "C", "rate": None, "label": None},
    ]
    assert sample.geometries is not None and len(sample.geometries) == 3 and sample.total_count == 3

    result = check(integrate(connector))
    assert result.structure.geometry_family == "polygon"
    assert result.structure.field("area_id").description == "k" and result.structure.field("rate").type == "number"


def test_inner_join_drops_features_without_a_table_row(tmp_path):
    sample = JoinedConnector(_areas(), _table(tmp_path), on=("area_id", "key"), how="inner").fetch_sample()
    assert [row["area_id"] for row in sample.rows] == ["011001", "011002"]
    assert sample.geometries == [_square(0), _square(1)] and sample.total_count is None


def test_download_writes_both_files_and_frames_carry_the_table_columns(tmp_path):
    connector = JoinedConnector(_areas(), _table(tmp_path), on=("area_id", "key"))
    target = tmp_path / "raw" / "areas.geojson"
    assert connector.raw_paths(target) == []
    with pytest.raises(FileNotFoundError):
        list(read_frames(connector, target))

    result = connector.download(target)

    table_file = tmp_path / "raw" / "areas.table.csv"
    assert [p.replace("\\", "/").rsplit("/", 1)[1] for p in result.paths] == ["areas.geojson", "areas.table.csv"]
    assert table_file.is_file() and result.rows == 3 and result.notes == ()
    assert connector.raw_paths(target) == [target, table_file]
    (frame,) = list(read_frames(connector, target))
    assert frame.crs.to_string() == "EPSG:25833" and frame.geom_type.tolist() == ["Polygon"] * 3
    assert frame["rate"].tolist()[:2] == [1.5, 2.5] and frame["rate"].isna().tolist() == [False, False, True]

    inner = JoinedConnector(_areas(), _table(tmp_path), on=("area_id", "key"), how="inner")
    (kept,) = list(read_frames(inner, target))
    assert kept["area_id"].tolist() == ["011001", "011002"] and kept["label"].tolist() == ["low", "high"]


def test_join_problems_are_reported(tmp_path):
    with pytest.raises(DiscoveryError, match="not unique: '011001'"):
        JoinedConnector(
            _areas(), _table(tmp_path, "key;rate\n011001;1\n011001;2\n"), on=("area_id", "key")
        ).fetch_sample()
    with pytest.raises(DiscoveryError, match="table has no key column 'code'"):
        JoinedConnector(_areas(), _table(tmp_path), on=("area_id", "code")).fetch_sample()
    with pytest.raises(DiscoveryError, match="features have no key column 'id'"):
        JoinedConnector(_areas(), _table(tmp_path), on=("id", "key")).fetch_sample()
    with pytest.raises(DiscoveryError, match=r"\['name'\] already exist"):
        JoinedConnector(_areas(), _table(tmp_path, "key;name\n011001;x\n"), on=("area_id", "key")).fetch_sample()
    renamed = _table(tmp_path, "key;name\n011001;x\n", rename={"name": "table_name"})
    assert JoinedConnector(_areas(), renamed, on=("area_id", "key")).fetch_sample().rows[0]["table_name"] == "x"
    with pytest.raises(DiscoveryError, match="how must be"):
        JoinedConnector(_areas(), _table(tmp_path), on=("area_id", "key"), how="outer")  # type: ignore[arg-type]
    with pytest.raises(DiscoveryError, match="on must name"):
        JoinedConnector(_areas(), _table(tmp_path), on=("area_id", ""))
    with pytest.raises(DiscoveryError, match="not unique"):
        bad = JoinedConnector(_areas(), _table(tmp_path, "key;rate\n1;1\n1;2\n"), on=("area_id", "key"))
        bad.download(tmp_path / "raw" / "areas.geojson")
