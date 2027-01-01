import json

import pytest
import respx

from opendata_schema.connectors import TabularConnector
from opendata_schema.core.profiler import profile
from opendata_schema.domain.errors import DiscoveryError
from opendata_schema.geo import read_frames
from opendata_schema.testing import InMemoryConnector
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


def test_read_frames_reads_geojson_pages_with_sidecar_crs(tmp_path):
    rows = [{"v": i} for i in range(3)]
    geometries = [{"type": "Point", "coordinates": [383400 + i, 5818700]} for i in range(3)]
    connector = InMemoryConnector(rows, geometries=geometries, crs="EPSG:25833")
    connector.download(tmp_path / "mem.geojson")
    (frame,) = list(read_frames(connector, tmp_path / "mem.geojson"))
    assert len(frame) == 3 and frame.crs is not None and frame.crs.to_epsg() == 25833
