"""Local or remote CSV, JSON and GeoJSON files."""

import csv
import io
import json
import logging
import shutil
from pathlib import Path
from typing import Any, Literal

from odadapter.connectors.http import Http, HttpOptions, Progress, write_meta
from odadapter.core.crs import normalise_crs
from odadapter.domain.errors import DiscoveryError
from odadapter.domain.source import Discovery, DownloadResult, LayerInfo, RawDataset, SourceRef
from odadapter.domain.structure import FieldSpec

logger = logging.getLogger(__name__)
Format = Literal["csv", "json", "geojson"]
ENCODINGS = ("utf-8-sig", "cp1252")
SNIFF_BYTES = 64 * 1024
_EXTENSIONS: dict[str, Format] = {".csv": "csv", ".tsv": "csv", ".txt": "csv", ".json": "json", ".geojson": "geojson"}


class TabularConnector:
    def __init__(
        self,
        location: str | Path,
        *,
        format: Format | None = None,
        encoding: str | None = None,
        delimiter: str | None = None,
        http: HttpOptions | None = None,
    ) -> None:
        self.location = str(location)
        self.is_remote = self.location.lower().startswith(("http://", "https://"))
        suffix = Path(self.location.split("?")[0]).suffix.lower()
        resolved = format or _EXTENSIONS.get(suffix)
        if resolved is None:
            raise DiscoveryError(f"cannot tell the format of {self.location}; pass format=")
        self.format: Format = resolved
        self.encoding = encoding
        self.delimiter = delimiter
        self.http_options = http or HttpOptions()
        self._http: Http | None = None

    @property
    def raw_format(self) -> str:
        return self.format

    @property
    def http(self) -> Http:
        if self._http is None:
            self._http = Http(self.http_options)
        return self._http

    @property
    def source(self) -> SourceRef:
        return SourceRef(kind="tabular", endpoint=self.location, version=self.format)

    def discover(self) -> Discovery:
        name = Path(self.location.split("?")[0]).name
        notes = ("remote file; size and row count are known after download",) if self.is_remote else ()
        total = None if self.is_remote else len(self._read(Path(self.location), limit=None).rows)
        return Discovery(
            source=self.source,
            title=name,
            layers=(LayerInfo(name=name, crs=None),),
            total_count=total,
            output_formats=(self.format,),
            supports_paging=False,
            notes=notes,
        )

    def declared(self) -> list[FieldSpec] | None:
        return None

    # ----------------------------------------------------------------- reading

    def _bytes(self) -> bytes:
        if self.is_remote:
            return self.http._send("GET", self.location).content
        return Path(self.location).read_bytes()

    def _decode(self, raw: bytes) -> str:
        candidates = (self.encoding,) if self.encoding else ENCODINGS
        for encoding in candidates:
            try:
                return raw.decode(encoding)
            except UnicodeDecodeError:
                continue
        raise DiscoveryError(f"{self.location}: cannot decode with {', '.join(candidates)}")

    def _parse(self, text: str, limit: int | None) -> RawDataset:
        if self.format == "csv":
            delimiter = self.delimiter or _sniff_delimiter(text[:SNIFF_BYTES])
            reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
            rows: list[dict[str, Any]] = []
            for index, row in enumerate(reader):
                if limit is not None and index >= limit:
                    break
                rows.append({key: value for key, value in row.items() if key is not None})
            columns = tuple(reader.fieldnames or ())
            sampled = limit is not None and len(rows) >= limit
            return RawDataset(source=self.source, rows=rows, sampled=sampled, columns=columns)
        payload = json.loads(text)
        if self.format == "geojson":
            features = payload.get("features") if isinstance(payload, dict) else None
            if not isinstance(features, list):
                raise DiscoveryError(f"{self.location}: not a GeoJSON FeatureCollection")
            selected = features if limit is None else features[:limit]
            crs_name = (payload.get("crs") or {}).get("properties", {}).get("name")
            return RawDataset(
                source=self.source,
                rows=[dict(feature.get("properties") or {}) for feature in selected],
                sampled=len(selected) < len(features),
                total_count=len(features),
                geometry_column="geometry",
                crs=normalise_crs(crs_name) or "OGC:CRS84",
                geometries=[feature.get("geometry") for feature in selected],
            )
        records = payload if isinstance(payload, list) else payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(records, list):
            raise DiscoveryError(f"{self.location}: expected a JSON array of objects")
        selected = records if limit is None else records[:limit]
        return RawDataset(
            source=self.source,
            rows=[dict(record) for record in selected],
            sampled=len(selected) < len(records),
            total_count=len(records),
        )

    def _read(self, path: Path, limit: int | None) -> RawDataset:
        return self._parse(self._decode(path.read_bytes()), limit)

    def fetch_sample(self, limit: int = 500) -> RawDataset:
        return self._parse(self._decode(self._bytes()), limit)

    def read_file(self, path: Path) -> RawDataset:
        return self._read(path, limit=None)

    # ---------------------------------------------------------------- download

    def raw_paths(self, path: Path) -> list[Path]:
        return [path] if path.is_file() else []

    def download(self, path: Path, progress: Progress | None = None) -> DownloadResult:
        if self.is_remote:
            size = self.http.download("GET", self.location, path, progress=progress)
        else:
            source_path = Path(self.location)
            if source_path.resolve() != path.resolve():
                path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source_path, path)
            size = path.stat().st_size
        dataset = self.read_file(path)
        meta = write_meta(
            path,
            {
                "source": self.source.model_dump(mode="json"),
                "crs": dataset.crs,
                "rows": len(dataset.rows),
                "bytes": size,
                "files": [path.name],
            },
        )
        return DownloadResult(
            paths=(str(path),), meta_path=str(meta), rows=len(dataset.rows), bytes=size, crs=dataset.crs
        )


def _sniff_delimiter(sample: str) -> str:
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        return ","
