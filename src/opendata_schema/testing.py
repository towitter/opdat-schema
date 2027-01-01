"""Test doubles for consumers: a connector that serves rows from memory and writes plain files."""

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from opendata_schema.connectors.http import write_meta
from opendata_schema.domain.source import Discovery, DownloadResult, LayerInfo, RawDataset, SourceRef
from opendata_schema.domain.structure import FieldSpec


class InMemoryConnector:
    """Implements ``SourceConnector`` without any I/O; ``download`` writes GeoJSON or a JSON array."""

    def __init__(
        self,
        rows: Sequence[dict[str, Any]],
        *,
        declared: Sequence[FieldSpec] | None = None,
        geometries: Sequence[Any] | None = None,
        crs: str | None = None,
        kind: str = "memory",
        layer: str = "rows",
    ) -> None:
        self.rows = [dict(row) for row in rows]
        self._declared = list(declared) if declared is not None else None
        self.geometries = list(geometries) if geometries is not None else None
        self.crs = crs
        self.kind = kind
        self.layer = layer
        self.raw_format = "geojson" if self.geometries is not None else "json"

    @property
    def source(self) -> SourceRef:
        return SourceRef(kind=self.kind, endpoint="memory://", layer=self.layer)

    def discover(self) -> Discovery:
        return Discovery(
            source=self.source,
            title="in-memory",
            layers=(LayerInfo(name=self.layer, crs=self.crs),),
            total_count=len(self.rows),
            crs=self.crs,
            supports_paging=True,
        )

    def declared(self) -> list[FieldSpec] | None:
        return list(self._declared) if self._declared is not None else None

    def fetch_sample(self, limit: int = 500) -> RawDataset:
        return RawDataset(
            source=self.source,
            rows=self.rows[:limit],
            sampled=len(self.rows) > limit,
            total_count=len(self.rows),
            geometry_column="geometry" if self.geometries is not None else None,
            crs=self.crs,
            geometries=None if self.geometries is None else self.geometries[:limit],
        )

    def raw_paths(self, path: Path) -> list[Path]:
        return [path] if path.is_file() else []

    def download(self, path: Path) -> DownloadResult:
        path.parent.mkdir(parents=True, exist_ok=True)
        if self.geometries is not None:
            payload: dict[str, Any] = {
                "type": "FeatureCollection",
                "features": [
                    {"type": "Feature", "properties": row, "geometry": geometry}
                    for row, geometry in zip(self.rows, self.geometries, strict=True)
                ],
            }
            if self.crs:
                payload["crs"] = {"type": "name", "properties": {"name": self.crs}}
            path.write_text(json.dumps(payload), encoding="utf-8")
        else:
            path.write_text(json.dumps(self.rows), encoding="utf-8")
        size = path.stat().st_size
        meta = write_meta(
            path,
            {"source": self.source.model_dump(mode="json"), "crs": self.crs, "rows": len(self.rows), "bytes": size},
        )
        return DownloadResult(paths=(str(path),), meta_path=str(meta), rows=len(self.rows), bytes=size, crs=self.crs)
