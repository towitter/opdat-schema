"""Local or remote CSV, JSON, GeoJSON and (with the ``arrow`` extra) Parquet files.

Files may sit inside a zip archive (``member=``). CSV and JSON rows can carry
decimal commas (``decimal=","``) and coordinates in two columns
(``point_columns=("lon", "lat")``), which the connector turns into point
geometries so such files profile and load like any geodata source.
"""

import csv
import io
import json
import logging
import re
import shutil
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from opdat_schema.connectors.http import Http, HttpOptions, Progress, write_meta
from opdat_schema.core.crs import normalise_crs
from opdat_schema.domain.errors import DiscoveryError
from opdat_schema.domain.source import Discovery, DownloadResult, LayerInfo, RawDataset, SourceRef
from opdat_schema.domain.structure import FieldSpec

logger = logging.getLogger(__name__)
Format = Literal["csv", "json", "geojson", "parquet"]
ENCODINGS = ("utf-8-sig", "cp1252")
SNIFF_BYTES = 64 * 1024
DEFAULT_POINT_CRS = "OGC:CRS84"  # longitude, latitude
_EXTENSIONS: dict[str, Format] = {
    ".csv": "csv",
    ".tsv": "csv",
    ".txt": "csv",
    ".json": "json",
    ".geojson": "geojson",
    ".parquet": "parquet",
}
_DECIMAL_COMMA_VALUE = re.compile(r"^[+-]?\d+,\d+$")


class TabularConnector:
    """One file (or one member of a zip archive) on disk or behind a URL.

    ``decimal=","`` converts values written with a decimal comma (``13,4635``) to
    numbers; values with thousands separators are left alone. ``point_columns``
    names the x and y columns (longitude and latitude for the default CRS) whose
    values become point geometries; rows without parseable coordinates get no
    geometry. ``crs`` defaults to ``OGC:CRS84`` and only matters with
    ``point_columns``.
    """

    def __init__(
        self,
        location: str | Path,
        *,
        format: Format | None = None,
        encoding: str | None = None,
        delimiter: str | None = None,
        member: str | None = None,
        decimal: str | None = None,
        point_columns: tuple[str, str] | None = None,
        crs: str | None = None,
        http: HttpOptions | None = None,
    ) -> None:
        self.location = str(location)
        self.is_remote = self.location.lower().startswith(("http://", "https://"))
        suffix = Path(self.location.split("?")[0]).suffix.lower()
        self.member = member
        if suffix == ".zip" and member is None:
            raise DiscoveryError(f"{self.location} is a zip archive; pass member= to choose a file inside it")
        resolved = format or _EXTENSIONS.get(Path(member).suffix.lower() if member is not None else suffix)
        if resolved is None:
            raise DiscoveryError(f"cannot tell the format of {member or self.location}; pass format=")
        self.format: Format = resolved
        self.encoding = encoding
        self.delimiter = delimiter
        if decimal not in (None, ",", "."):
            raise DiscoveryError(f"decimal must be ',' or '.', not {decimal!r}")
        self.decimal = decimal
        if point_columns is not None and (len(point_columns) != 2 or not all(point_columns)):
            raise DiscoveryError("point_columns must name the x and y columns, e.g. ('lon', 'lat')")
        if point_columns is not None and self.format == "geojson":
            raise DiscoveryError("point_columns does not apply to GeoJSON, which carries its own geometries")
        self.point_columns = point_columns
        self.crs = (normalise_crs(crs) or DEFAULT_POINT_CRS) if crs else DEFAULT_POINT_CRS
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
        return SourceRef(kind="tabular", endpoint=self.location, layer=self.member, version=self.format)

    @property
    def _name(self) -> str:
        return Path(self.member or self.location.split("?")[0]).name

    def discover(self) -> Discovery:
        notes = ("remote file; size and row count are known after download",) if self.is_remote else ()
        total: int | None = None
        if not self.is_remote:
            if self.format == "parquet" and self.member is None:
                total = _parquet_row_count(Path(self.location))
            else:
                total = len(self._read(Path(self.location), limit=None).rows)
        return Discovery(
            source=self.source,
            title=self._name,
            layers=(LayerInfo(name=self._name, crs=self.crs if self.point_columns else None),),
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

    def _payload(self, source: Path | bytes) -> bytes:
        """The bytes of the file to parse: the member when the source is a zip archive."""
        raw = source if isinstance(source, bytes) else source.read_bytes()
        if self.member is None:
            return raw
        try:
            archive = zipfile.ZipFile(io.BytesIO(raw))
        except zipfile.BadZipFile as error:
            raise DiscoveryError(f"{self.location} is not a zip archive") from error
        with archive:
            if self.member not in archive.namelist():
                names = ", ".join(archive.namelist()[:20])
                raise DiscoveryError(f"{self.location} has no member {self.member!r}; members: {names}")
            return archive.read(self.member)

    def _decode(self, raw: bytes) -> str:
        candidates = (self.encoding,) if self.encoding else ENCODINGS
        for encoding in candidates:
            try:
                return raw.decode(encoding)
            except UnicodeDecodeError:
                continue
        raise DiscoveryError(f"{self.location}: cannot decode with {', '.join(candidates)}")

    def _number(self, value: Any) -> Any:
        """A decimal-comma string as a float; everything else unchanged."""
        if self.decimal == "," and isinstance(value, str) and _DECIMAL_COMMA_VALUE.match(value):
            return float(value.replace(",", "."))
        return value

    def _point(self, row: Mapping[str, Any]) -> dict[str, Any] | None:
        assert self.point_columns is not None
        coordinates = []
        for column in self.point_columns:
            value = self._number(row.get(column))
            if isinstance(value, str):
                value = value.strip()
            if value is None or value == "":
                return None
            try:
                coordinates.append(float(value))
            except (TypeError, ValueError):
                return None
        return {"type": "Point", "coordinates": coordinates}

    def _dataset(self, rows: list[dict[str, Any]], **fields: Any) -> RawDataset:
        if self.decimal == ",":
            rows = [{key: self._number(value) for key, value in row.items()} for row in rows]
        if self.point_columns is None:
            return RawDataset(source=self.source, rows=rows, **fields)
        return RawDataset(
            source=self.source,
            rows=rows,
            geometry_column="geometry",
            crs=self.crs,
            geometries=[self._point(row) for row in rows],
            **fields,
        )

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
            return self._dataset(rows, sampled=sampled, columns=columns)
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
        return self._dataset(
            [dict(record) for record in selected], sampled=len(selected) < len(records), total_count=len(records)
        )

    def _parse_parquet(self, source: Path | bytes, limit: int | None) -> RawDataset:
        """Rows from a Parquet file; GeoParquet geometry (WKB) becomes GeoJSON when shapely is available."""
        parquet = _pyarrow_parquet()
        reader = parquet.ParquetFile(io.BytesIO(source) if isinstance(source, bytes) else str(source))
        total = int(reader.metadata.num_rows)
        if limit is None:
            table = reader.read()
        else:
            batches = []
            remaining = limit
            for batch in reader.iter_batches(batch_size=max(1, min(limit, 65_536))):
                batches.append(batch.slice(0, remaining))
                remaining -= batch.num_rows
                if remaining <= 0:
                    break
            table = reader.schema_arrow.empty_table() if not batches else _concat(parquet, batches)
        geo_meta = _geoparquet_metadata(reader.schema_arrow.metadata)
        rows = table.to_pylist()
        geometry_column = geo_meta.get("primary_column") if geo_meta else None
        geometries: list[Any] | None = None
        crs: str | None = None
        if geometry_column and geometry_column in table.column_names:
            crs = _geoparquet_crs(geo_meta["columns"].get(geometry_column, {}))
            wkb = [row.pop(geometry_column) for row in rows]
            geometries = _wkb_to_geojson(wkb)
            if geometries is None:
                geometry_column = None  # shapely absent: geometry left out of the profile
        if geometries is None and self.point_columns is not None:
            return self._dataset(rows, sampled=len(rows) < total, total_count=total, columns=tuple(table.column_names))
        return RawDataset(
            source=self.source,
            rows=rows,
            sampled=len(rows) < total,
            total_count=total,
            geometry_column=geometry_column,
            crs=crs,
            geometries=geometries,
            columns=tuple(name for name in table.column_names if name != geometry_column),
        )

    def _read(self, path: Path, limit: int | None) -> RawDataset:
        if self.format == "parquet":
            return self._parse_parquet(self._payload(path) if self.member is not None else path, limit)
        return self._parse(self._decode(self._payload(path)), limit)

    def fetch_sample(self, limit: int = 500) -> RawDataset:
        if not self.is_remote:
            return self._read(Path(self.location), limit)
        raw = self._bytes()
        if self.format == "parquet":
            return self._parse_parquet(self._payload(raw), limit)
        return self._parse(self._decode(self._payload(raw)), limit)

    def read_file(self, path: Path) -> RawDataset:
        return self._read(path, limit=None)

    # ---------------------------------------------------------------- download

    def raw_paths(self, path: Path) -> list[Path]:
        return [path] if path.is_file() else []

    def download(self, path: Path, progress: Progress | None = None) -> DownloadResult:
        unchanged = False
        if self.is_remote:
            downloaded = self.http.download("GET", self.location, path, progress=progress)
            size, unchanged = downloaded.bytes, downloaded.unchanged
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
                "member": self.member,
                "unchanged": unchanged,
            },
        )
        return DownloadResult(
            paths=(str(path),),
            meta_path=str(meta),
            rows=len(dataset.rows),
            bytes=size,
            crs=dataset.crs,
            unchanged=unchanged,
        )


def _sniff_delimiter(sample: str) -> str:
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        return ","


# ---------------------------------------------------------------------- parquet


def _pyarrow_parquet() -> Any:
    try:
        import pyarrow.parquet as parquet
    except ImportError as error:
        raise DiscoveryError("Parquet support needs pyarrow: install opdat-schema[arrow]") from error
    return parquet


def _concat(parquet: Any, batches: list[Any]) -> Any:
    import pyarrow

    return pyarrow.Table.from_batches(batches)


def _parquet_row_count(path: Path) -> int:
    return int(_pyarrow_parquet().ParquetFile(str(path)).metadata.num_rows)


def _geoparquet_metadata(metadata: Mapping[bytes, bytes] | None) -> dict[str, Any]:
    if not metadata or b"geo" not in metadata:
        return {}
    try:
        loaded = json.loads(metadata[b"geo"].decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return {}
    return loaded if isinstance(loaded, dict) and isinstance(loaded.get("columns"), dict) else {}


def _geoparquet_crs(column: Mapping[str, Any]) -> str | None:
    """GeoParquet stores PROJJSON; the default (absent) CRS is OGC:CRS84."""
    if "crs" not in column:
        return "OGC:CRS84"
    crs = column.get("crs")
    if crs is None:
        return "OGC:CRS84"
    if isinstance(crs, dict):
        identifier = crs.get("id") or {}
        if identifier.get("authority") and identifier.get("code") is not None:
            return normalise_crs(f"{identifier['authority']}:{identifier['code']}")
        return None
    return normalise_crs(str(crs))


def _wkb_to_geojson(values: list[Any]) -> list[Any] | None:
    try:
        import shapely
        from shapely.geometry import mapping
    except ImportError:
        return None
    return [None if value is None else mapping(shapely.from_wkb(value)) for value in values]
