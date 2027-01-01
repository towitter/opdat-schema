import json
import math
import zipfile

import pytest
import respx

from opdat_schema import check, integrate
from opdat_schema.connectors import RasterConnector
from opdat_schema.domain.errors import DiscoveryError
from opdat_schema.domain.ports import SourceConnector
from opdat_schema.geo import read_frames

np = pytest.importorskip("numpy")
tifffile = pytest.importorskip("tifffile")

NAN = float("nan")
# 3 columns x 2 rows of 50 m cells; the upper-left corner is at (1000, 2100).
NO2 = [[11.0, 12.0, 999.0], [999.0, 14.0, 999.0]]
PM10 = [[21.0, 999.0, 999.0], [24.0, 25.0, 999.0]]


def _tiff(path, values, *, epsg=25833, nodata="999", origin=(1000.0, 2100.0), cell=50.0, point=False, dtype="float64"):
    keys = [1, 1, 0, 1 if epsg is None else 2, 1025, 0, 1, 2 if point else 1]
    if epsg is not None:
        keys += [3072, 0, 1, epsg]
    tags = [
        (33550, "d", 3, (cell, cell, 0.0), True),
        (33922, "d", 6, (0.0, 0.0, 0.0, origin[0], origin[1], 0.0), True),
        (34735, "H", len(keys), tuple(keys), True),
    ]
    if nodata is not None:
        tags.append((42113, "s", 0, nodata, True))
    tifffile.imwrite(path, np.array(values, dtype=dtype), extratags=tags)
    return path


def _archive(tmp_path, second=PM10, **options):
    path = tmp_path / "model.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.write(_tiff(tmp_path / "a.tif", NO2), "grids/2025_no2.tif")
        archive.write(_tiff(tmp_path / "b.tif", second, **options), "grids/2025_pm10.tif")
        archive.writestr("readme.txt", "modelled annual means")
    return path


LAYERS = {"no2": "grids/2025_no2.tif", "pm10": "grids/2025_pm10.tif"}


def test_cells_of_aligned_rasters_become_rows(tmp_path):
    connector = RasterConnector(_archive(tmp_path), layers=LAYERS)

    assert isinstance(connector, SourceConnector) and connector.raw_format == "geotiff"
    assert connector.source.kind == "raster" and connector.source.layer == "no2,pm10"
    dataset = connector.fetch_sample()
    assert dataset.columns == ("no2", "pm10") and dataset.crs == "EPSG:25833"
    # Row-major order; the right-hand column holds no value in either raster and is left out.
    assert dataset.rows == [
        {"no2": 11.0, "pm10": 21.0},
        {"no2": 12.0, "pm10": None},
        {"no2": None, "pm10": 24.0},
        {"no2": 14.0, "pm10": 25.0},
    ]
    assert [g["coordinates"] for g in dataset.geometries] == [
        [1025.0, 2075.0],
        [1075.0, 2075.0],
        [1025.0, 2025.0],
        [1075.0, 2025.0],
    ]
    assert dataset.total_count == 4 and not dataset.sampled

    discovery = connector.discover()
    assert discovery.total_count == 4 and discovery.crs == "EPSG:25833"
    assert [(layer.name, layer.title) for layer in discovery.layers] == list(LAYERS.items())
    assert "grid of 3 x 2 cells of 50 x 50" in discovery.notes

    result = check(integrate(connector))
    assert result.structure.geometry_family == "point" and result.structure.crs == "EPSG:25833"
    assert result.structure.field("no2").type == "number" and result.structure.field("no2").role == "measure"


def test_sample_is_spread_over_the_grid(tmp_path):
    values = np.arange(100, dtype="float64").reshape(10, 10)
    connector = RasterConnector(_tiff(tmp_path / "ramp.tif", values, nodata=None))
    sample = connector.fetch_sample(4)
    assert [row["ramp"] for row in sample.rows] == [0.0, 33.0, 66.0, 99.0]
    assert sample.sampled and sample.total_count == 100


def test_download_keeps_the_archive_and_reads_as_frames(tmp_path):
    connector = RasterConnector(_archive(tmp_path), layers=LAYERS)
    result = connector.download(tmp_path / "raw" / "air.zip")
    assert result.rows == 4 and result.crs == "EPSG:25833" and result.notes == ()
    meta = json.loads((tmp_path / "raw" / "air.zip.meta.json").read_text(encoding="utf-8"))
    assert meta["columns"] == ["no2", "pm10"]
    assert meta["grid"] == {"width": 3, "height": 2, "cell_size": [50.0, 50.0], "origin": [1000.0, 2100.0]}

    frames = list(read_frames(connector, tmp_path / "raw" / "air.zip", chunk_size=3))
    assert [len(frame) for frame in frames] == [3, 1]
    assert frames[0]["no2"].tolist()[:2] == [11.0, 12.0] and math.isnan(frames[0]["no2"].tolist()[2])
    assert frames[1]["pm10"].tolist() == [25.0] and frames[1].crs.to_string() == "EPSG:25833"
    assert (frames[1].geometry.x.iloc[0], frames[1].geometry.y.iloc[0]) == (1075.0, 2025.0)


def test_single_files_name_their_column_and_keep_integers(tmp_path):
    heights = _tiff(tmp_path / "heights.tif", [[3, 0], [7, 9]], nodata="0", dtype="int16")
    assert RasterConnector(heights).fetch_sample().rows == [{"heights": 3}, {"heights": 7}, {"heights": 9}]
    named = RasterConnector(heights, layers={"height_m": "heights.tif"}, nodata=7)
    assert [row["height_m"] for row in named.fetch_sample().rows] == [3, 0, 9]  # the option replaces the file's tag

    # The no-data tag is decimal text; a float32 raster holds the nearest float32, which still has to match.
    single = _tiff(tmp_path / "single.tif", [[0.1, 0.5]], nodata="0.1", dtype="float32")
    assert RasterConnector(single).fetch_sample().rows == [{"single": 0.5}]

    # Every .tif member is read when no layers are given; NaN is always "no value".
    archive = _archive(tmp_path, second=[[NAN, 2.0, NAN], [NAN, NAN, NAN]], nodata=None)
    rows = RasterConnector(archive).fetch_sample().rows
    assert rows == [
        {"2025_no2": 11.0, "2025_pm10": None},
        {"2025_no2": 12.0, "2025_pm10": 2.0},
        {"2025_no2": 14.0, "2025_pm10": None},
    ]


def test_point_rasters_and_missing_crs(tmp_path):
    # For a point raster the tiepoint is the centre of the upper-left cell, not its corner.
    points = RasterConnector(_tiff(tmp_path / "points.tif", [[1.0]], point=True))
    assert points.fetch_sample().geometries == [{"type": "Point", "coordinates": [1000.0, 2100.0]}]

    plain = _tiff(tmp_path / "plain.tif", [[1.0]], epsg=None)
    with pytest.raises(DiscoveryError, match="names no EPSG code"):
        RasterConnector(plain).fetch_sample()
    assert RasterConnector(plain, crs="EPSG:3035").fetch_sample().crs == "EPSG:3035"


def test_remote_archive(tmp_path):
    payload = _archive(tmp_path).read_bytes()
    with respx.mock() as mock:
        mock.get("https://geo.example/model.zip").respond(content=payload)
        connector = RasterConnector("https://geo.example/model.zip", layers=LAYERS)
        discovery = connector.discover()
        assert discovery.total_count is None and [layer.name for layer in discovery.layers] == ["no2", "pm10"]
        assert len(connector.fetch_sample()) == 4
        assert connector.download(tmp_path / "copy.zip").rows == 4


def test_rasters_that_cannot_be_read(tmp_path):
    with pytest.raises(DiscoveryError, match="needs a column name"):
        RasterConnector("model.zip", layers={" ": "a.tif"})
    with pytest.raises(DiscoveryError, match="has no member 'grids/so2.tif'; rasters: grids/2025_no2.tif"):
        RasterConnector(_archive(tmp_path), layers={"so2": "grids/so2.tif"}).fetch_sample()
    shifted = _archive(tmp_path, origin=(1050.0, 2100.0))
    with pytest.raises(DiscoveryError, match="not on the same grid"):
        RasterConnector(shifted).fetch_sample()
    other_crs = _archive(tmp_path, epsg=25832)
    with pytest.raises(DiscoveryError, match="differ in CRS"):
        RasterConnector(other_crs).fetch_sample()

    tifffile.imwrite(tmp_path / "rgb.tif", np.zeros((2, 2, 3), dtype="uint8"), photometric="rgb")
    with pytest.raises(DiscoveryError, match="only single-band rasters"):
        RasterConnector(tmp_path / "rgb.tif", crs="EPSG:25833").fetch_sample()
    tifffile.imwrite(tmp_path / "unplaced.tif", np.zeros((2, 2), dtype="float32"))
    with pytest.raises(DiscoveryError, match="no pixel scale and tiepoint"):
        RasterConnector(tmp_path / "unplaced.tif").fetch_sample()
    (tmp_path / "broken.tif").write_bytes(b"not a tiff")
    with pytest.raises(DiscoveryError, match="could not be read as a GeoTIFF"):
        RasterConnector(tmp_path / "broken.tif").fetch_sample()
    with zipfile.ZipFile(tmp_path / "empty.zip", "w") as archive:
        archive.writestr("readme.txt", "no rasters here")
    with pytest.raises(DiscoveryError, match="holds no GeoTIFF"):
        RasterConnector(tmp_path / "empty.zip").fetch_sample()
    with pytest.raises(DiscoveryError, match="one column, not several"):
        RasterConnector(tmp_path / "a.tif", layers={"x": "a.tif", "y": "a.tif"}).fetch_sample()
    with pytest.raises(DiscoveryError, match="does not exist"):
        RasterConnector(tmp_path / "missing.tif").fetch_sample()
