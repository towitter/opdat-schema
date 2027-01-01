"""Geospatial extras: shapely-based geometry statistics and GeoDataFrame readers.

Importing this module requires ``opdat_schema[geo]``. The core never imports it
unconditionally; the profiler falls back to pure GeoJSON statistics.
"""

from collections import Counter
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import geopandas as gpd
import pyogrio
import shapely
from shapely.geometry import shape

from opdat_schema.core.spatial import SpatialStats
from opdat_schema.domain.ports import SourceConnector

READ_CHUNK_SIZE = 100_000


def to_shapely(geometries: Sequence[Any]) -> list[Any]:
    return [None if g is None else (g if hasattr(g, "geom_type") else shape(g)) for g in geometries]


def spatial_stats(geometries: Sequence[Any]) -> SpatialStats:
    """Type counts, empties, invalid count and bounds using shapely (accepts GeoJSON dicts or shapely geometries)."""
    objects = to_shapely(geometries)
    present = [g for g in objects if g is not None]
    missing = len(objects) - len(present)
    if not present:
        return SpatialStats(count=len(objects), types={}, empty=missing, invalid=0, bounds=None)
    array = shapely.from_wkb(shapely.to_wkb([g for g in present]))
    types: Counter[str] = Counter(str(name) for name in shapely.get_type_id(array).tolist())
    type_names = Counter(
        {shapely.GeometryType(int(code)).name.title().replace("_", ""): n for code, n in types.items()}
    )
    named = {_canonical_name(name): count for name, count in type_names.items()}
    empty_mask = shapely.is_empty(array)
    invalid = int((~shapely.is_valid(array[~empty_mask])).sum()) if (~empty_mask).any() else 0
    bounds_array = shapely.bounds(array[~empty_mask])
    bounds = None
    if len(bounds_array):
        bounds = (
            float(bounds_array[:, 0].min()),
            float(bounds_array[:, 1].min()),
            float(bounds_array[:, 2].max()),
            float(bounds_array[:, 3].max()),
        )
    return SpatialStats(
        count=len(objects),
        types=dict(sorted(named.items())),
        empty=missing + int(empty_mask.sum()),
        invalid=invalid,
        bounds=bounds,
    )


def _canonical_name(name: str) -> str:
    return {
        "Linestring": "LineString",
        "Multilinestring": "MultiLineString",
        "Multipoint": "MultiPoint",
        "Multipolygon": "MultiPolygon",
        "Geometrycollection": "GeometryCollection",
        "Linearring": "LinearRing",
    }.get(name, name)


def read_frames(
    connector: SourceConnector, path: Path, chunk_size: int = READ_CHUNK_SIZE
) -> Iterator[gpd.GeoDataFrame]:
    """Yield the downloaded data as GeoDataFrame chunks, whatever the connector's raw format."""
    from opdat_schema.connectors.join import JoinedConnector
    from opdat_schema.connectors.overpass import OverpassConnector
    from opdat_schema.connectors.raster import RasterConnector

    if isinstance(connector, JoinedConnector):
        if not connector.raw_paths(path):
            raise FileNotFoundError(f"No downloaded files for the join at {path}")
        table = connector.read_table(path)
        for frame in read_frames(connector.geometries, path, chunk_size):
            yield _join_frame(connector, frame, table)
        return
    paths = connector.raw_paths(path)
    if not paths:
        raise FileNotFoundError(f"No downloaded files for {connector.source.kind} at {path}")
    if connector.raw_format == "overpass-json":
        if not isinstance(connector, OverpassConnector):
            raise TypeError("overpass-json files need an OverpassConnector to be read")
        for raw in paths:
            dataset = connector.read_file(raw)
            frame = gpd.GeoDataFrame(
                dataset.rows,
                geometry=[shape(g) if g is not None else None for g in (dataset.geometries or [])],
                crs=dataset.crs,
            )
            yield frame
        return
    if connector.raw_format == "geotiff":
        if not isinstance(connector, RasterConnector):
            raise TypeError("geotiff files need a RasterConnector to be read")
        for raw in paths:
            grid = connector.read_grid(raw)
            for start in range(0, len(grid), chunk_size):
                part = slice(start, start + chunk_size)
                yield gpd.GeoDataFrame(
                    {name: values[part] for name, values in grid.columns.items()},
                    geometry=gpd.points_from_xy(grid.x[part], grid.y[part]),
                    crs=grid.crs,
                )
        return
    if connector.raw_format in {"csv", "json", "parquet", "xlsx", "gtfs"}:
        for raw in paths:
            dataset = _read_rows(connector, raw)
            if dataset.geometries is None:
                yield gpd.GeoDataFrame(dataset.rows, geometry=None)
            else:
                yield gpd.GeoDataFrame(
                    dataset.rows,
                    geometry=[shape(g) if g is not None else None for g in dataset.geometries],
                    crs=dataset.crs,
                )
        return
    crs_fallback = _sidecar_crs(path)
    for raw in paths:
        offset = 0
        while True:
            chunk = pyogrio.read_dataframe(raw, skip_features=offset, max_features=chunk_size)
            if chunk.empty:
                break
            if chunk.crs is None and crs_fallback:
                chunk = chunk.set_crs(crs_fallback)
            yield chunk
            offset += len(chunk)


def _read_rows(connector: SourceConnector, raw: Path) -> Any:
    from opdat_schema.connectors.gtfs import GtfsDeparturesConnector
    from opdat_schema.connectors.tabular import TabularConnector

    if isinstance(connector, TabularConnector | GtfsDeparturesConnector):
        return connector.read_file(raw)
    raise TypeError(f"Cannot read {connector.raw_format} files produced by {type(connector).__name__}")


def _join_frame(connector: Any, frame: gpd.GeoDataFrame, table: Any) -> gpd.GeoDataFrame:
    """``frame`` with the table columns of a ``JoinedConnector`` attached by key."""
    left = connector.on[0]
    if left not in frame.columns:
        raise KeyError(f"the features have no key column {left!r}")
    lookup = connector.lookup(table)
    added = connector.added_columns(table, [name for name in frame.columns if name != frame.geometry.name])
    keys = frame[left].astype(str).str.strip()
    if connector.how == "inner":
        matched = keys.isin(list(lookup)).to_numpy()
        frame, keys = frame[matched], keys[matched]
    frame = frame.copy()
    for name in added:
        frame[name] = [lookup[key].get(name) if key in lookup else None for key in keys]
    return frame


def _sidecar_crs(path: Path) -> str | None:
    import json

    meta = path.with_name(f"{path.name}.meta.json")
    if meta.is_file():
        value = json.loads(meta.read_text(encoding="utf-8")).get("crs")
        return str(value) if value else None
    return None
