import json

import pytest
import shapely

from opendata_schema.connectors import TabularConnector
from opendata_schema.core.profiler import profile
from opendata_schema.domain.errors import DiscoveryError
from opendata_schema.geo import read_frames

pa = pytest.importorskip("pyarrow", reason="pyarrow (arrow extra) not importable here", exc_type=ImportError)
pq = pytest.importorskip("pyarrow.parquet", exc_type=ImportError)


def _write_geoparquet(path, rows=6):
    points = [shapely.Point(383400 + i * 10, 5818700) for i in range(rows)]
    table = pa.table(
        {
            "id": pa.array(range(rows), pa.int64()),
            "kind": pa.array(["a", "b"] * (rows // 2)),
            "geometry": pa.array([shapely.to_wkb(p) for p in points], pa.binary()),
        }
    )
    geo = {
        "version": "1.0.0",
        "primary_column": "geometry",
        "columns": {
            "geometry": {
                "encoding": "WKB",
                "geometry_types": ["Point"],
                "crs": {"type": "ProjectedCRS", "id": {"authority": "EPSG", "code": 25833}},
            }
        },
    }
    table = table.replace_schema_metadata({b"geo": json.dumps(geo).encode()})
    pq.write_table(table, path, row_group_size=2)


def test_parquet_sample_reads_only_the_needed_row_groups(tmp_path):
    path = tmp_path / "places.parquet"
    pq.write_table(pa.table({"id": list(range(10)), "value": [i * 1.5 for i in range(10)]}), path, row_group_size=3)
    connector = TabularConnector(path)

    sample = connector.fetch_sample(4)
    full = connector.read_file(path)

    assert connector.discover().total_count == 10 and connector.raw_format == "parquet"
    assert [row["id"] for row in sample.rows] == [0, 1, 2, 3] and sample.sampled and sample.total_count == 10
    assert len(full) == 10 and not full.sampled and full.geometries is None
    assert profile(full).column("value").inferred_type == "number"


def test_geoparquet_geometry_and_crs_are_decoded(tmp_path):
    path = tmp_path / "points.parquet"
    _write_geoparquet(path)
    dataset = TabularConnector(path).fetch_sample()

    assert dataset.columns == ("id", "kind") and "geometry" not in dataset.rows[0]
    assert dataset.crs == "EPSG:25833" and dataset.geometry_column == "geometry"
    assert dataset.geometries[0] == {"type": "Point", "coordinates": (383400.0, 5818700.0)}
    spatial = profile(dataset).spatial
    assert spatial is not None and spatial.geometry_family == "point" and spatial.is_projected is True

    result = TabularConnector(path).download(tmp_path / "copy.parquet")
    assert result.rows == 6 and result.crs == "EPSG:25833"
    (frame,) = list(read_frames(TabularConnector(path), tmp_path / "copy.parquet"))
    assert len(frame) == 6 and frame.crs.to_epsg() == 25833 and frame.geometry.geom_type.eq("Point").all()


def test_remote_parquet_is_sampled_from_the_downloaded_bytes(tmp_path):
    import respx

    path = tmp_path / "remote.parquet"
    pq.write_table(pa.table({"a": [1, 2, 3]}), path)
    with respx.mock() as mock:
        mock.get("https://data.example/x.parquet").respond(content=path.read_bytes())
        connector = TabularConnector("https://data.example/x.parquet")
        assert connector.discover().total_count is None
        assert [row["a"] for row in connector.fetch_sample(2).rows] == [1, 2]


def test_missing_pyarrow_gives_an_install_hint(tmp_path, monkeypatch):
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name.startswith("pyarrow"):
            raise ImportError("no pyarrow")
        return real_import(name, *args, **kwargs)

    path = tmp_path / "x.parquet"
    pq.write_table(pa.table({"a": [1]}), path)
    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(DiscoveryError, match=r"opendata-schema\[arrow\]"):
        TabularConnector(path).fetch_sample()
