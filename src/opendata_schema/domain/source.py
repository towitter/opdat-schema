"""What a source is, what discovery finds there, and the in-memory exchange object."""

from dataclasses import dataclass, field
from typing import Any

from opendata_schema.domain.base import Model


class SourceRef(Model):
    """Identifies one dataset at one source; stored in every profile, structure and baseline."""

    kind: str
    endpoint: str
    layer: str | None = None
    query: str | None = None
    version: str | None = None


class LayerInfo(Model):
    name: str
    title: str | None = None
    crs: str | None = None


class Discovery(Model):
    """What a connector learned from the source's own metadata before downloading data."""

    source: SourceRef
    title: str | None = None
    layers: tuple[LayerInfo, ...] = ()
    total_count: int | None = None
    crs: str | None = None
    output_formats: tuple[str, ...] = ()
    supports_paging: bool | None = None
    count_default: int | None = None
    notes: tuple[str, ...] = ()


class DownloadResult(Model):
    paths: tuple[str, ...]
    meta_path: str
    rows: int | None
    bytes: int
    crs: str | None = None
    pages: int = 1
    notes: tuple[str, ...] = ()
    unchanged: bool = False  # the source answered 304 Not Modified; files were kept


@dataclass(frozen=True)
class RawDataset:
    """A sample (or small dataset) in memory: one dict per row plus optional geometries.

    ``geometries`` holds one entry per row: GeoJSON geometry dicts by default, or
    shapely geometries when the ``[geo]`` extra produced them. The profiler accepts
    both.
    """

    source: SourceRef
    rows: list[dict[str, Any]]
    sampled: bool
    total_count: int | None = None
    geometry_column: str | None = None
    crs: str | None = None
    geometries: list[Any] | None = None
    columns: tuple[str, ...] = field(default=())

    def __post_init__(self) -> None:
        if not self.columns:
            seen: dict[str, None] = {}
            for row in self.rows:
                for key in row:
                    seen.setdefault(key, None)
            object.__setattr__(self, "columns", tuple(seen))
        if self.geometries is not None and len(self.geometries) != len(self.rows):
            raise ValueError("geometries must have one entry per row")

    def __len__(self) -> int:
        return len(self.rows)
