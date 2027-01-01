"""Geometry statistics without any geospatial dependency (GeoJSON dicts only)."""

from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from opendata_schema.domain.profile import GeometryFamily

FAMILIES: dict[str, GeometryFamily] = {
    "Point": "point",
    "MultiPoint": "point",
    "LineString": "line",
    "MultiLineString": "line",
    "LinearRing": "line",
    "Polygon": "polygon",
    "MultiPolygon": "polygon",
}


@dataclass(frozen=True)
class SpatialStats:
    count: int
    types: dict[str, int]
    empty: int
    invalid: int | None
    bounds: tuple[float, float, float, float] | None


def family_of(types: Iterable[str]) -> GeometryFamily:
    families = {FAMILIES.get(name, "mixed") for name in types}
    if not families:
        return "none"
    if len(families) == 1:
        return families.pop()
    return "mixed"


def _positions(coordinates: Any) -> Iterator[tuple[float, float]]:
    if not isinstance(coordinates, Sequence) or isinstance(coordinates, str | bytes):
        return
    if len(coordinates) >= 2 and all(isinstance(item, int | float) for item in coordinates[:2]):
        yield float(coordinates[0]), float(coordinates[1])
        return
    for item in coordinates:
        yield from _positions(item)


def geojson_stats(geometries: Sequence[Any]) -> SpatialStats:
    """Type counts, empties and bounds from GeoJSON geometry dicts; validity is unknown without shapely."""
    types: Counter[str] = Counter()
    empty = 0
    min_x = min_y = float("inf")
    max_x = max_y = float("-inf")
    seen = False
    for geometry in geometries:
        if geometry is None:
            empty += 1
            continue
        if not isinstance(geometry, dict):
            raise TypeError("GeoJSON geometries must be dicts; install opendata_schema[geo] for other geometry objects")
        kind = str(geometry.get("type", "Unknown"))
        types[kind] += 1
        coordinates: Any
        if kind == "GeometryCollection":
            members: Sequence[Any] = geometry.get("geometries") or []
            coordinates = [member.get("coordinates") for member in members]
        else:
            coordinates = geometry.get("coordinates")
        positions = list(_positions(coordinates))
        if not positions:
            empty += 1
            continue
        seen = True
        for x, y in positions:
            min_x, min_y = min(min_x, x), min(min_y, y)
            max_x, max_y = max(max_x, x), max(max_y, y)
    bounds = (min_x, min_y, max_x, max_y) if seen else None
    return SpatialStats(
        count=len(geometries), types=dict(sorted(types.items())), empty=empty, invalid=None, bounds=bounds
    )
