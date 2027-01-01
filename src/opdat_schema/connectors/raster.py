"""Raster grids as rows: one point per cell of a GeoTIFF, one column per raster.

Modelled surfaces (air pollutants, noise, heights) are often published as GeoTIFF
rasters, several to a zip archive, one raster per quantity. ``RasterConnector``
brings them into the adapter's row model: every cell that holds a value becomes
one row whose geometry is the centre of the cell, with one column per raster.
From there a raster is profiled, drift-checked and read like any point dataset.
Requires the ``[raster]`` extra (tifffile and numpy).
"""

import io
import shutil
import zipfile
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

from opdat_schema.connectors.http import Http, HttpOptions, Progress, write_meta
from opdat_schema.domain.errors import DiscoveryError
from opdat_schema.domain.source import Discovery, DownloadResult, LayerInfo, RawDataset, SourceRef
from opdat_schema.domain.structure import FieldSpec

SUFFIXES = (".tif", ".tiff")
NODATA_TAG = 42113  # GDAL_NODATA
PIXEL_SCALE_TAG, TIEPOINT_TAG = 33550, 33922
USER_DEFINED = 32767  # GeoTIFF code for "no EPSG code, see the other keys"
TOLERANCE = 1e-6


@dataclass(frozen=True)
class Grid:
    """The cells of one or more aligned rasters that hold a value, in row-major order.

    ``columns`` maps a column name to one float per cell (NaN where that raster
    has no value there); ``x`` and ``y`` are the cell centres in ``crs``.
    """

    columns: dict[str, Any]
    x: Any
    y: Any
    crs: str
    width: int
    height: int
    cell_size: tuple[float, float]
    origin: tuple[float, float]  # upper-left corner of the upper-left cell
    integer_columns: frozenset[str] = frozenset()

    def __len__(self) -> int:
        return len(self.x)


@dataclass(frozen=True)
class _Layer:
    member: str
    values: Any  # 2-D float array, NaN where there is no value
    is_integer: bool
    width: int
    height: int
    cell_size: tuple[float, float]
    origin: tuple[float, float]
    crs: str | None

    def frame(self) -> tuple[float, ...]:
        return (self.width, self.height, *self.cell_size, *self.origin)


class RasterConnector:
    """One row per cell of a GeoTIFF, or of several aligned GeoTIFFs in a zip archive.

    ``layers`` maps a column name to the archive member that holds it, as
    ``{"no2": "2025_no2.tif"}``. Without it every ``.tif`` member becomes a column
    named after its file. A bare GeoTIFF gives one column, named after the file
    or after the only key of ``layers``.

    A cell is a row when at least one raster has a value there; a cell counts as
    empty where the raster holds its no-data value (the ``GDAL_NODATA`` tag, or
    ``nodata``) or NaN. The geometry is the cell centre in the CRS of the file
    (``crs`` overrides it, and is required when the file names none).

    Limits: one band per file, north-up grids placed by a pixel scale and a
    tiepoint (no rotated rasters), and rasters in one archive must share the same
    grid. Uncompressed and deflate-compressed files are read as installed; LZW or
    predictor compression additionally needs the ``imagecodecs`` package. The whole
    raster is held in memory.
    """

    raw_format = "geotiff"

    def __init__(
        self,
        location: str | Path,
        *,
        layers: Mapping[str, str] | None = None,
        crs: str | None = None,
        nodata: float | None = None,
        http: HttpOptions | None = None,
    ) -> None:
        self.location = str(location)
        self.is_remote = self.location.lower().startswith(("http://", "https://"))
        self.layers = dict(layers) if layers else None
        if self.layers is not None and any(not name.strip() for name in self.layers):
            raise DiscoveryError("layers needs a column name for every raster")
        self.crs = crs
        self.nodata = nodata
        self.http_options = http or HttpOptions()
        self._http: Http | None = None

    @property
    def http(self) -> Http:
        if self._http is None:
            self._http = Http(self.http_options)
        return self._http

    @property
    def _name(self) -> str:
        return Path(self.location.split("?")[0]).name

    @property
    def source(self) -> SourceRef:
        return SourceRef(
            kind="raster",
            endpoint=self.location,
            layer=",".join(self.layers) if self.layers else None,
            query="one row per cell with a value; geometry is the cell centre",
        )

    def discover(self) -> Discovery:
        notes = ["one row per raster cell with a value; the geometry is the cell centre"]
        grid = None if self.is_remote else self.read_grid(Path(self.location))
        if grid is None:
            notes.append("remote file; grid size and cell count are known after download")
        else:
            notes.append(f"grid of {grid.width} x {grid.height} cells of {grid.cell_size[0]:g} x {grid.cell_size[1]:g}")
        names = list(grid.columns) if grid is not None else list(self.layers or ())
        crs = grid.crs if grid is not None else self.crs
        return Discovery(
            source=self.source,
            title=self._name,
            layers=tuple(LayerInfo(name=name, title=(self.layers or {}).get(name), crs=crs) for name in names),
            total_count=None if grid is None else len(grid),
            crs=crs,
            output_formats=("geotiff",),
            supports_paging=False,
            notes=tuple(notes),
        )

    def declared(self) -> list[FieldSpec] | None:
        return None

    # ------------------------------------------------------------------ reading

    def _members(self, source: Path | IO[bytes]) -> Iterator[tuple[str, str, IO[bytes]]]:
        """(column, member name, file) for every raster to read."""
        if not zipfile.is_zipfile(source):
            if self.layers is not None and len(self.layers) != 1:
                raise DiscoveryError(f"{self.location} is a single raster: layers may name one column, not several")
            column = next(iter(self.layers)) if self.layers else Path(self._name).stem
            if isinstance(source, Path):
                with source.open("rb") as handle:
                    yield column, self._name, handle
            else:
                source.seek(0)
                yield column, self._name, source
            return
        if not isinstance(source, Path):
            source.seek(0)
        with zipfile.ZipFile(source) as archive:
            rasters = [name for name in archive.namelist() if name.lower().endswith(SUFFIXES)]
            wanted = self.layers or {Path(name).stem: name for name in rasters}
            if not wanted:
                raise DiscoveryError(f"{self.location} holds no GeoTIFF (.tif) file")
            if self.layers is None and len(wanted) != len(rasters):
                raise DiscoveryError(f"{self.location}: two rasters share a file name; name the columns with layers")
            for column, member in wanted.items():
                if member not in archive.namelist():
                    listed = ", ".join(rasters[:30]) or "none"
                    raise DiscoveryError(f"{self.location} has no member {member!r}; rasters: {listed}")
                yield column, member, io.BytesIO(archive.read(member))

    def _layer(self, member: str, handle: IO[bytes]) -> _Layer:
        tifffile, numpy = _tifffile(), _numpy()
        try:
            with tifffile.TiffFile(handle) as tif:
                page = tif.pages[0]
                shape, samples = tuple(page.shape), int(page.samplesperpixel)
                tags = dict(tif.geotiff_metadata or {})
                stored = page.tags.get(NODATA_TAG)
                # Read the placement from the tags themselves: the key directory, and with it
                # tifffile's GeoTIFF metadata, is absent from files that name no CRS.
                placement = [page.tags.get(code) for code in (PIXEL_SCALE_TAG, TIEPOINT_TAG)]
                raw = page.asarray() if samples == 1 and len(shape) == 2 else None
        except (tifffile.TiffFileError, ValueError, KeyError, OSError) as error:
            raise DiscoveryError(f"{member} could not be read as a GeoTIFF: {error}") from error
        if raw is None:
            raise DiscoveryError(f"{member} has {samples} bands in shape {shape}; only single-band rasters are read")
        scale, tiepoint = (None if tag is None else tag.value for tag in placement)
        if not scale or not tiepoint or len(tiepoint) < 6 or not scale[0] or not scale[1]:
            raise DiscoveryError(f"{member} has no pixel scale and tiepoint; rotated or unplaced rasters are not read")
        width_x, width_y = abs(float(scale[0])), abs(float(scale[1]))
        # A tiepoint ties raster position (i, j) to a map position: a cell corner, or a cell centre for point rasters.
        shift = 0.5 if _code(tags.get("GTRasterTypeGeoKey")) == 2 else 0.0
        left = float(tiepoint[3]) - (float(tiepoint[0]) + shift) * width_x
        top = float(tiepoint[4]) + (float(tiepoint[1]) + shift) * width_y

        values = raw.astype("float64")
        nodata = self.nodata if self.nodata is not None else _number(None if stored is None else stored.value)
        if nodata is not None and not numpy.isnan(nodata):
            # The tag is decimal text: compare it as the file's own float type, or 0.1 never equals a float32 0.1.
            marker = float(raw.dtype.type(nodata)) if raw.dtype.kind == "f" else nodata
            values[values == marker] = numpy.nan
        return _Layer(
            member=member,
            values=values,
            is_integer=raw.dtype.kind in "iu",
            width=int(shape[1]),
            height=int(shape[0]),
            cell_size=(width_x, width_y),
            origin=(left, top),
            crs=self.crs or _crs(tags),
        )

    def _grid(self, source: Path | IO[bytes]) -> Grid:
        numpy = _numpy()
        layers: dict[str, _Layer] = {}
        for column, member, handle in self._members(source):
            layers[column] = self._layer(member, handle)
        first = next(iter(layers.values()))
        for layer in layers.values():
            if any(abs(a - b) > TOLERANCE for a, b in zip(layer.frame(), first.frame(), strict=True)):
                raise DiscoveryError(
                    f"{self.location}: {layer.member} and {first.member} are not on the same grid"
                    " (size, cell size or origin differ)"
                )
            if layer.crs != first.crs:
                raise DiscoveryError(f"{self.location}: {layer.member} and {first.member} differ in CRS")
        if first.crs is None:
            raise DiscoveryError(f"{self.location} names no EPSG code; pass crs='EPSG:...'")
        filled = numpy.zeros((first.height, first.width), dtype=bool)
        for layer in layers.values():
            filled |= ~numpy.isnan(layer.values)
        rows, columns = numpy.nonzero(filled)
        return Grid(
            columns={name: layer.values[rows, columns] for name, layer in layers.items()},
            x=first.origin[0] + (columns + 0.5) * first.cell_size[0],
            y=first.origin[1] - (rows + 0.5) * first.cell_size[1],
            crs=first.crs,
            width=first.width,
            height=first.height,
            cell_size=first.cell_size,
            origin=first.origin,
            integer_columns=frozenset(name for name, layer in layers.items() if layer.is_integer),
        )

    def read_grid(self, path: Path) -> Grid:
        """The downloaded rasters as arrays: the fast way to read every cell."""
        if not path.is_file():
            raise DiscoveryError(f"{path} does not exist")
        return self._grid(path)

    def _dataset(self, grid: Grid, limit: int | None) -> RawDataset:
        numpy = _numpy()
        total = len(grid)
        if limit is None or limit >= total:
            picked = numpy.arange(total)
        else:  # spread the sample over the whole grid; the first cells are one edge of it
            picked = numpy.unique(numpy.linspace(0, total - 1, max(limit, 0)).round().astype(int))
        names = list(grid.columns)
        series = []
        for name in names:
            values = grid.columns[name][picked]
            cast: Any = int if name in grid.integer_columns else float
            series.append(
                [None if missing else cast(value) for value, missing in zip(values, numpy.isnan(values), strict=True)]
            )
        rows = [dict(zip(names, cells, strict=True)) for cells in zip(*series, strict=True)]
        points = zip(grid.x[picked].tolist(), grid.y[picked].tolist(), strict=True)
        return RawDataset(
            source=self.source,
            rows=rows,
            sampled=len(rows) < total,
            total_count=total,
            geometry_column="geometry",
            crs=grid.crs,
            geometries=[{"type": "Point", "coordinates": [x, y]} for x, y in points],
            columns=tuple(names),
        )

    def fetch_sample(self, limit: int = 500) -> RawDataset:
        """``limit`` cells spread evenly over the grid. A remote file is fetched into memory and read whole."""
        if not self.is_remote:
            return self._dataset(self.read_grid(Path(self.location)), limit)
        return self._dataset(self._grid(io.BytesIO(self.http._send("GET", self.location).content)), limit)

    def read_file(self, path: Path) -> RawDataset:
        return self._dataset(self.read_grid(path), limit=None)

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
        grid = self.read_grid(path)
        meta = write_meta(
            path,
            {
                "source": self.source.model_dump(mode="json"),
                "crs": grid.crs,
                "rows": len(grid),
                "bytes": size,
                "files": [path.name],
                "columns": list(grid.columns),
                "grid": {
                    "width": grid.width,
                    "height": grid.height,
                    "cell_size": list(grid.cell_size),
                    "origin": list(grid.origin),
                },
                "unchanged": unchanged,
            },
        )
        return DownloadResult(
            paths=(str(path),),
            meta_path=str(meta),
            rows=len(grid),
            bytes=size,
            crs=grid.crs,
            unchanged=unchanged,
        )


def _tifffile() -> Any:
    try:
        import tifffile
    except ImportError as error:
        raise DiscoveryError("Raster support needs tifffile: install opdat-schema[raster]") from error
    return tifffile


def _numpy() -> Any:
    try:
        import numpy
    except ImportError as error:
        raise DiscoveryError("Raster support needs numpy: install opdat-schema[raster]") from error
    return numpy


def _code(value: Any) -> int | None:
    """A GeoTIFF key as its integer code (tifffile returns enum members for the codes it knows)."""
    value = getattr(value, "value", value)
    return int(value) if isinstance(value, int | float) else None


def _number(value: Any) -> float | None:
    """The no-data tag as a number; the tag is text, sometimes NUL-terminated."""
    try:
        return float(str(value).strip().strip("\x00")) if value is not None else None
    except ValueError:
        return None


def _crs(tags: Mapping[str, Any]) -> str | None:
    for key in ("ProjectedCSTypeGeoKey", "GeographicTypeGeoKey"):
        code = _code(tags.get(key))
        if code and code != USER_DEFINED:
            return f"EPSG:{code}"
    return None
