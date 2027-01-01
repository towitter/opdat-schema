import json

import pytest
import respx

from opdat_schema.connectors import TabularConnector
from opdat_schema.core.profiler import profile
from opdat_schema.domain.errors import DiscoveryError
from opdat_schema.geo import read_frames
from opdat_schema.testing import InMemoryConnector
from tests.conftest import FIXTURES


def test_csv_with_semicolons_and_decimal_commas():
    connector = TabularConnector(FIXTURES / "decimal_comma.csv")
    sample = connector.fetch_sample(2)
    assert sample.columns == ("id", "name", "price", "postcode", "updated") and sample.sampled
    assert sample.rows[0]["price"] == "1.234,50"
    full = connector.fetch_sample(500)
    assert len(full) == 3 and not full.sampled and connector.discover().total_count == 3
    profiled = profile(full)
    assert profiled.column("price").patterns == ("decimal_comma",)
    assert profiled.column("postcode").patterns == ("numeric_string", "leading_zeros")
    assert profiled.column("updated").inferred_type == "date" and profiled.column("updated").null_count == 1


def test_encoding_fallback_and_explicit_delimiter(tmp_path):
    path = tmp_path / "latin.csv"
    path.write_bytes("a|b\nStraße|1\n".encode("cp1252"))
    sample = TabularConnector(path, delimiter="|").fetch_sample()
    assert sample.rows == [{"a": "Straße", "b": "1"}]
    with pytest.raises(DiscoveryError):
        TabularConnector(tmp_path / "no-extension")


def test_json_and_geojson_files(tmp_path):
    records = tmp_path / "rows.json"
    records.write_text(json.dumps([{"a": 1}, {"a": 2}]), encoding="utf-8")
    sample = TabularConnector(records).fetch_sample(1)
    assert sample.rows == [{"a": 1}] and sample.sampled and sample.total_count == 2

    geo = tmp_path / "points.geojson"
    geo.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:EPSG::25833"}},
                "features": [
                    {"type": "Feature", "properties": {"v": 1}, "geometry": {"type": "Point", "coordinates": [1, 2]}}
                ],
            }
        ),
        encoding="utf-8",
    )
    dataset = TabularConnector(geo).fetch_sample()
    assert dataset.crs == "EPSG:25833" and dataset.geometries == [{"type": "Point", "coordinates": [1, 2]}]
    result = TabularConnector(geo).download(tmp_path / "copy.geojson")
    assert result.rows == 1 and result.crs == "EPSG:25833" and (tmp_path / "copy.geojson.meta.json").is_file()


def test_remote_csv_is_downloaded(tmp_path):
    with respx.mock() as mock:
        mock.get("https://data.example/x.csv").respond(text="a,b\n1,2\n")
        connector = TabularConnector("https://data.example/x.csv")
        assert connector.discover().total_count is None
        assert connector.fetch_sample().rows == [{"a": "1", "b": "2"}]
        result = connector.download(tmp_path / "x.csv")
    assert result.rows == 1 and (tmp_path / "x.csv").read_text() == "a,b\n1,2\n"
    (frame,) = list(read_frames(connector, tmp_path / "x.csv"))
    assert list(frame.columns) == ["a", "b"]


ARCHIVE_CSV = "id;lon;lat;value;note\n1;13,4635;52,4977;1,5;a\n2;13,5;52,5;;b\n3;;;2,25;c\n"


def _archive(path, members):
    import zipfile

    with zipfile.ZipFile(path, "w") as archive:
        for name, text in members.items():
            archive.writestr(name, text)
    return path


def test_zip_member_with_decimal_commas_and_point_columns(tmp_path):
    archive = _archive(tmp_path / "data.zip", {"csv/rows.csv": ARCHIVE_CSV, "readme.txt": "x"})
    connector = TabularConnector(archive, member="csv/rows.csv", decimal=",", point_columns=("lon", "lat"))

    assert connector.format == "csv" and connector.source.layer == "csv/rows.csv"
    discovery = connector.discover()
    assert discovery.total_count == 3 and discovery.title == "rows.csv" and discovery.layers[0].crs == "OGC:CRS84"

    sample = connector.fetch_sample()
    assert sample.rows[0] == {"id": "1", "lon": 13.4635, "lat": 52.4977, "value": 1.5, "note": "a"}
    assert sample.rows[1]["value"] == ""  # empty stays empty, integers stay strings
    assert sample.crs == "OGC:CRS84" and sample.geometry_column == "geometry"
    assert sample.geometries == [
        {"type": "Point", "coordinates": [13.4635, 52.4977]},
        {"type": "Point", "coordinates": [13.5, 52.5]},
        None,
    ]
    profiled = profile(sample)
    assert profiled.column("value").inferred_type == "number"
    assert profiled.column("id").inferred_type == "string"

    result = connector.download(tmp_path / "copy.zip")
    assert result.rows == 3 and result.crs == "OGC:CRS84"
    (frame,) = list(read_frames(connector, tmp_path / "copy.zip"))
    assert frame.crs is not None and frame.crs.to_string() == "OGC:CRS84"
    assert frame.geometry.isna().tolist() == [False, False, True]


def test_zip_archives_need_an_existing_member(tmp_path):
    archive = _archive(tmp_path / "data.zip", {"a.csv": "x\n1\n"})
    with pytest.raises(DiscoveryError, match="member="):
        TabularConnector(archive)
    with pytest.raises(DiscoveryError, match="members: a.csv"):
        TabularConnector(archive, member="b.csv").fetch_sample()
    (tmp_path / "plain.zip").write_bytes(b"not a zip")
    with pytest.raises(DiscoveryError, match="not a zip archive"):
        TabularConnector(tmp_path / "plain.zip", member="a.csv").fetch_sample()


def test_point_columns_with_projected_crs_and_option_validation(tmp_path):
    path = tmp_path / "points.csv"
    path.write_text("x,y,n\n383400,5818700,1\nbad,5818700,2\n", encoding="utf-8")
    sample = TabularConnector(path, point_columns=("x", "y"), crs="urn:ogc:def:crs:EPSG::25833").fetch_sample()
    assert sample.crs == "EPSG:25833"
    assert sample.geometries == [{"type": "Point", "coordinates": [383400.0, 5818700.0]}, None]
    with pytest.raises(DiscoveryError, match="point_columns"):
        TabularConnector(path, point_columns=("x",))  # type: ignore[arg-type]
    with pytest.raises(DiscoveryError, match="decimal"):
        TabularConnector(path, decimal=";")
    with pytest.raises(DiscoveryError, match="GeoJSON"):
        TabularConnector(tmp_path / "x.geojson", point_columns=("x", "y"))


def test_remote_zip_member_is_sampled_and_downloaded(tmp_path):
    archive = _archive(tmp_path / "remote.zip", {"stops.txt": "stop_id,stop_lat,stop_lon\nA,52.5,13.4\n"})
    with respx.mock() as mock:
        mock.get("https://data.example/feed.zip").respond(content=archive.read_bytes())
        connector = TabularConnector(
            "https://data.example/feed.zip", member="stops.txt", point_columns=("stop_lon", "stop_lat")
        )
        assert connector.discover().total_count is None
        assert connector.fetch_sample().geometries == [{"type": "Point", "coordinates": [13.4, 52.5]}]
        result = connector.download(tmp_path / "feed.zip")
    assert result.rows == 1 and result.crs == "OGC:CRS84"
    meta = json.loads((tmp_path / "feed.zip.meta.json").read_text(encoding="utf-8"))
    assert meta["member"] == "stops.txt" and meta["source"]["layer"] == "stops.txt"
    (frame,) = list(read_frames(connector, tmp_path / "feed.zip"))
    assert list(frame.columns) == ["stop_id", "stop_lat", "stop_lon", "geometry"]


def test_read_frames_reads_geojson_pages_with_sidecar_crs(tmp_path):
    rows = [{"v": i} for i in range(3)]
    geometries = [{"type": "Point", "coordinates": [383400 + i, 5818700]} for i in range(3)]
    connector = InMemoryConnector(rows, geometries=geometries, crs="EPSG:25833")
    connector.download(tmp_path / "mem.geojson")
    (frame,) = list(read_frames(connector, tmp_path / "mem.geojson"))
    assert len(frame) == 3 and frame.crs is not None and frame.crs.to_epsg() == 25833
