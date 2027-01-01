# Changelog

All notable changes to `opdat-schema` are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow semantic versioning.

## [0.4.0] - 2027-01-01

### Added
- `RasterConnector(location, layers=, crs=, nodata=)` (extra `[raster]`: tifffile, numpy) reads a
  GeoTIFF, or several aligned GeoTIFFs in a zip archive, as rows: one point per cell that holds a
  value (the cell centre, in the CRS of the file) with one column per raster. No-data cells and
  NaN are left out. Samples are spread evenly over the grid; the grid size, cell size and origin
  are recorded in `.meta.json`; `opdat_schema.geo.read_frames` builds the GeoDataFrames straight
  from the arrays. Limits: one band per file, north-up grids, all rasters of an archive on the
  same grid; LZW or predictor compression additionally needs the `imagecodecs` package.
- CLI: `--kind raster` (inferred for `.tif` and `.tiff` locations); `--crs` also sets the CRS of a
  raster that names none.

## [0.3.0] - 2027-01-01

### Added
- Excel workbooks in `TabularConnector` (`.xlsx`, `.xlsm`; extra `[xlsx]`, openpyxl): `sheet=` picks
  the worksheet, wrapped header cells become single-spaced text, empty rows are skipped, dates
  become ISO strings.
- `TabularConnector(header_row=N)` for CSV and Excel files that start with titles or notes,
  `na_values=("-",)` for placeholders that mean "no value", and `rename={source: new}` for column
  names (applied last; an absent source name is ignored so a changed header shows up as drift).
- `JoinedConnector(geometries, table, on=(feature_key, table_key), how="left" | "inner")` attaches
  the columns of a table to the features of any geodata connector. It samples, downloads (the
  table is stored next to the geometry file) and reads both; `opdat_schema.geo.read_frames` yields
  the joined GeoDataFrames. Keys are compared as stripped text; a repeated table key or a column
  clash raises.
- `GtfsDeparturesConnector(location, window=, weekday=, service_date=)`: one row per boardable stop
  of a GTFS feed with the departures in a time window on one service day (by default the busiest
  date of the weekday), as points in `OGC:CRS84`. The service day is recorded in `.meta.json`.
- CLI: `--sheet`, `--header-row`, `--na`; `--kind gtfs` with `--window HH:MM-HH:MM` and `--weekday`.

## [0.2.0] - 2027-01-01

### Added
- `TabularConnector(member=...)` reads one file inside a zip archive (local or remote); the archive
  is what gets downloaded and the member is read from it, so GTFS feeds and zipped CSV exports need
  no unpacking step.
- `TabularConnector(decimal=",")` converts decimal-comma values to numbers.
- `TabularConnector(point_columns=("lon", "lat"), crs=...)` builds point geometries from two
  coordinate columns (default CRS `OGC:CRS84`), so plain CSV files profile, validate and load as
  geodata. `opdat_schema.geo.read_frames` yields them as GeoDataFrames with that CRS.
- CLI: `--member`, `--decimal`, `--point-columns x,y` and `--crs` on `discover` and `integrate`;
  `.zip` locations are recognised as tabular.

## [0.1.0] - 2027-01-01

First public release, extracted from the Micro-Location-Scorer repository where it was developed
under the working name `odadapter`.

### Added
- Connectors: OGC WFS (GetCapabilities, DescribeFeatureType with field documentation, bounded
  sampling, paged downloads that follow `next` links and refuse silent truncation), OpenStreetMap
  Overpass (declarative tag rules that generate the query and classify the result), tabular files
  (CSV, JSON, GeoJSON; Parquet with the `arrow` extra). HTTP conditional requests
  (ETag / Last-Modified) and `Retry-After` handling.
- Core: deterministic sample profiler (tabular statistics, patterns, spatial checks), rule-based
  structure analyzer, drift engine with breaking / warning / info classification, CRS normalisation.
- Emitters: JSON Schema 2020-12, Frictionless Table Schema, source manifest, Pandera schema source,
  Pydantic v2 model source.
- Typer CLI (`opdat-schema discover | integrate | diff`), `py.typed`, strict typing, offline test
  suite (respx, hypothesis, protocol contracts).
