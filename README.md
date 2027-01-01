# opdat-schema

[![CI](https://github.com/towitter/opdat-schema/actions/workflows/ci.yml/badge.svg)](https://github.com/towitter/opdat-schema/actions/workflows/ci.yml)

**Universal Open-Data Adapter** for Python: discover what an open-data source offers, profile a
sample deterministically, infer a typed structure, detect drift against a stored baseline and emit
schemas. First-class support for the feeds generic ETL tools neglect: OGC **WFS**, OpenStreetMap via
**Overpass**, **GTFS** timetables, **GeoTIFF** rasters of modelled surfaces, and the
CSV/Excel/JSON/GeoJSON files of data portals, including statistics tables that have to be joined to
area polygons, with CRS, geometry and bounding-box awareness built in.

```bash
pip install "opdat-schema[cli]"            # pure-Python core: pydantic, httpx, tenacity
pip install "opdat-schema[geo,cli]"        # + shapely, pyproj, pyogrio, geopandas for geometry validity and GeoDataFrames
pip install "opdat-schema[arrow]"          # + pyarrow for Parquet / GeoParquet files
pip install "opdat-schema[xlsx]"           # + openpyxl for Excel workbooks
pip install "opdat-schema[raster]"         # + tifffile, numpy for GeoTIFF rasters
pip install "opdat-schema[pandera]"        # + pandera, to build the emitted DataFrameSchema as a live object
```

## Sixty-second demo

```bash
opdat-schema discover https://gdi.berlin.de/services/wfs/ua_stratlaerm_2022
opdat-schema integrate https://gdi.berlin.de/services/wfs/ua_stratlaerm_2022 \
    --layer ua_stratlaerm_2022:aa_fp_gesamt2022 --emit json-schema --emit manifest --out out/
```

```
stage       seconds        rows  note
discover      0.532   3,799,746
declared      0.028          12  declared schema
sample        0.247         500
profile       0.008          11
analyze       0.000          12
total         0.815
12 fields; geometry point; CRS EPSG:25833 (projected); ~3799746 rows; keys: importid
  importid                integer  identifier required  Schlüssel
  str_den                 number   measure    nullable  Lärmindex L_DEN (Tag/Abend/Nacht) des Straßenverkehrs in dB(A)
  ...
wrote out/ua_stratlaerm_2022_aa_fp_gesamt2022.structure.json
```

The structure file is the **baseline**. Commit it, and every later run reports what changed:

```bash
opdat-schema integrate <url> --layer <layer> --baseline out/<layer>.structure.json --strict
# exit 2 and "BREAKING: str_den: type number → string" when the provider changes the feed
```

From Python:

```python
from pathlib import Path
from opdat_schema import WfsConnector, integrate, check

connector = WfsConnector("https://gdi.berlin.de/services/wfs/ua_stratlaerm_2022", "ua_stratlaerm_2022:aa_fp_gesamt2022")
result = integrate(connector, baseline=Path("baseline.structure.json"))
check(result)  # raises SchemaDriftError on breaking drift
result.structure.fields  # typed fields, nullability, roles, provider documentation
result.profile.spatial  # CRS, geometry types, validity, bounds, plausibility
result.report.stages  # seconds, rows and bytes per stage
connector.download(Path("data/raw/noise.geojson"))  # paged, complete or an explicit TruncatedResponseError
```

## What it does

```
connectors (I/O)                       core (pure computation)                          emitters
───────────────────────────────────    ─────────────────────────────────────────────    ───────────────────
WfsConnector             discover      profile(RawDataset) → DatasetProfile             JsonSchemaEmitter
OverpassConnector        declared      analyze(profile, declared) → InferredStructure   TableSchemaEmitter
TabularConnector         fetch_sample  diff(baseline, current) → SchemaDiff             ManifestEmitter
JoinedConnector          download                                                       PanderaEmitter
GtfsDeparturesConnector                                                                 PydanticCodeEmitter
RasterConnector
```

1. **Discover**: GetCapabilities (layers, CRS, output formats, paging constraints, `CountDefault`),
   a one-feature probe for the feature count; for Overpass the generated query and categories; for
   files the format and row count; for local GTFS feeds and rasters the stop count or the grid.
2. **Declared**: DescribeFeatureType parsed with the standard library, keeping `xsd:documentation`,
   `nillable` and `minOccurs`, so provider field descriptions travel with the structure.
3. **Sample**: `count=N` GetFeature, `out center tags N`, the first N rows of a file or N stops of a
   GTFS feed, or N cells spread evenly over a raster.
4. **Profile**: types, null ratios, cardinality, patterns (ISO dates, decimal commas, leading
   zeros, UUIDs, URLs), sample statistics, and for geometries CRS, type counts, empties, validity,
   bounds and a plausibility check (degrees in a projected CRS and vice versa).
5. **Analyze**: declared schema wins for type, nullability and description; observation fills roles
   (identifier, measure, category, text, timestamp, geometry), enums and primary-key candidates.
6. **Diff**: name-keyed comparison with a stable severity table (below).
7. **Emit**: JSON Schema 2020-12, Frictionless Table Schema, a JSON source manifest for your own
   catalog, a Pandera `DataFrameSchema` as Python source, or a Pydantic v2 model module.

### Guarantees

- **Deterministic**: the same rows in any order produce the same profile fingerprint; the structure
  fingerprint covers structure only (never sample statistics), so re-sampling an unsorted WFS layer
  does not trigger drift.
- **Complete or loud**: WFS downloads follow the server's `next` links, fall back to
  `count`/`startIndex` paging and stop only when `numberReturned` adds up to `numberMatched`.
  A silently truncated response raises `TruncatedResponseError` instead of pretending to be complete.
- **Query and parser cannot drift apart**: Overpass categories are declared once as `TagRule`s that
  generate the query *and* classify the downloaded elements.
- **Refresh-friendly**: downloads are conditional (`If-None-Match` / `If-Modified-Since` from the
  validators of the previous download) and a 304 keeps the files; `Retry-After` is honoured on 429/503.
- **Zero-bloat core**: profiling runs on samples in pure Python. Geometry validity, GeoDataFrames
  and `pyproj` CRS knowledge live in the `[geo]` extra; without it the profiler still reports
  geometry types, bounds and plausibility from GeoJSON.

### Drift severities

| Change | Severity |
| --- | --- |
| field removed; type change other than integer→number; CRS change; geometry family change | breaking |
| required→nullable; typed→null (sample flicker); category value removed; row count beyond ±50 %; CRS no longer reported; geometry appeared/disappeared | warning |
| field added; nullable→required; integer→number; null→typed; description, role or order change; new category value | info |

CRS identifiers are normalised first (`urn:ogc:def:crs:EPSG::25833`,
`http://www.opengis.net/def/crs/EPSG/0/25833` and `EPSG:25833` are the same).

## Connectors

| Connector | Discovery | Declared schema | Sample | Download |
| --- | --- | --- | --- | --- |
| `WfsConnector(url, type_name, version="2.0.0", page_size=None)` | GetCapabilities + count probe | DescribeFeatureType XSD | GetFeature `count=N` | paged GeoJSON, `next` links, truncation detection, `.meta.json` sidecar |
| `OverpassConnector(url, area, categories, keep_tags=("name",))` | categories and generated query | fixed columns + kept tags | `out center tags N` | one JSON file |
| `TabularConnector(location, format=None, encoding=None, delimiter=None, member=None, decimal=None, point_columns=None, crs=None, sheet=None, header_row=1, na_values=(), rename=None)` | format, row count for local files | none | first N rows; delimiter sniffing, UTF-8/cp1252 fallback; Parquet and GeoParquet (WKB, PROJJSON CRS) with `[arrow]`; Excel with `[xlsx]` | copy or HTTP download |
| `JoinedConnector(geometries, table, on=(feature_key, table_key), how="left")` | that of `geometries` | that of `geometries` | sample of the features with the table columns attached | both files side by side |
| `GtfsDeparturesConnector(location, window=("07:00", "09:00"), weekday="tuesday", service_date=None)` | stop count for local feeds | fixed columns | stops with their departures (the timetable is read in full) | the feed zip; service day in `.meta.json` |
| `RasterConnector(location, layers=None, crs=None, nodata=None)` | grid size and cell count for local files | none | cells spread evenly over the grid (a remote file is fetched whole) | the GeoTIFF or zip; grid in `.meta.json` |
| `opdat_schema.testing.InMemoryConnector(rows, geometries=...)` | in memory | optional | rows | GeoJSON/JSON file |

Data-portal files often come zipped, with decimal commas and with coordinates in two columns
(German accident atlases, GTFS feeds). The tabular connector handles all three declaratively:

```python
TabularConnector(
    "https://www.opengeodata.nrw.de/produkte/transport_verkehr/unfallatlas/Unfallorte2024_EPSG25832_CSV.zip",
    member="csv/Unfallorte2024_LinRef.csv",  # the file inside the archive (the zip itself is what gets downloaded)
    decimal=",",  # "13,4635" -> 13.4635; values with thousands separators are left alone
    point_columns=("XGCSWGS84", "YGCSWGS84"),  # x, y columns become point geometries; crs= defaults to OGC:CRS84
)
```

Statistics are often published as a report-style workbook keyed by an area code, while the areas
are a WFS layer. Read the sheet, then join it to the polygons; the result profiles, drift-checks
and loads as one geodata source:

```python
rates = TabularConnector(
    "https://www.berlin.de/polizei/_assets/dienststellen/lka/fallzahlen_hz-2016-2025.xlsx",
    sheet="HZ_2025",
    header_row=5,  # titles above the header; wrapped header cells become single-spaced text
    na_values=("-",),  # placeholders that mean "no value"
    rename={"LOR-Schlüssel (Bezirksregion)": "lor", "Fahrrad- diebstahl": "bike_theft"},
)
areas = WfsConnector("https://gdi.berlin.de/services/wfs/lor_2021", "lor_2021:b_lor_bzr_2021")
crime = JoinedConnector(areas, rates, on=("bzr_id", "lor"))  # keys compared as text; totals without an area drop out
```

`how="left"` (default) keeps every feature and leaves the table columns null where nothing matches;
`"inner"` drops those features. A repeated table key or a column-name clash is an error.

A GTFS feed lists stops and millions of stop events, but not how often something leaves from a
stop. `GtfsDeparturesConnector` derives that: one row per boardable stop with `departures` and
`departures_per_hour` for a time window on one service day.

```python
GtfsDeparturesConnector(
    "https://unternehmen.vbb.de/fileadmin/user_upload/VBB/Dokumente/API-Datensaetze/gtfs-mastscharf/GTFS.zip",
    window=("07:00", "09:00"),  # half-open: 07:00:00 counts, 09:00:00 does not
    weekday="tuesday",  # the Tuesday with the most trips, so holidays are skipped; or service_date="2027-01-12"
)
```

The last stop of a trip is not counted (nothing departs from a terminus), times belong to the
service day (trips of the day before that run past midnight are not added) and `frequencies.txt`
is not expanded. Sampling a remote feed fetches the whole zip, because the count needs the full
timetable.

Modelled surfaces such as air-pollutant concentrations come as GeoTIFF rasters, often several to a
zip, one per quantity. `RasterConnector` (extra `[raster]`) turns them into rows: one point per
cell that holds a value, with one column per raster.

```python
RasterConnector(
    "https://gdi.berlin.de/data/ua_luftschadstoffbelastung_2025/atom/luftschadstoffbelastung_2025.zip",
    layers={  # column name -> member of the zip; without it every .tif becomes a column named after its file
        "no2": "2025_pollutant_grid_avg_no2.tif",
        "pm2_5": "2025_pollutant_grid_avg_pm2_5.tif",
    },
)
```

The geometry is the cell centre in the CRS of the file (`crs=` when the file names none). A cell is
left out where every raster holds its no-data value (the file's own tag, or `nodata=`) or NaN. The
rasters of one archive must share the same grid. Not read: files with several bands and rotated
grids. Uncompressed and deflate-compressed files work as installed; LZW or predictor compression
additionally needs the `imagecodecs` package. The whole raster is held in memory, so this suits
model grids of a city, not country-wide elevation tiles.

All connectors take `http=HttpOptions(timeout, user_agent, retries)`; pass your own User-Agent,
public APIs expect one. `opdat_schema.geo.read_frames(connector, path)` (extra `[geo]`) yields the
downloaded data as GeoDataFrame chunks whatever the raw format.

Implement the `SourceConnector` protocol (`source`, `raw_format`, `discover`, `declared`,
`fetch_sample`, `download`, `raw_paths`) to add a source type; `SchemaEmitter` to add an output
format; `SemanticEnricher` to plug in a renamer or describer (an LLM-based enricher is a planned
plug-in, not a core dependency).

## How it compares

| | opdat-schema | frictionless-py | dlt | OWSLib | ydata-profiling |
| --- | --- | --- | --- | --- | --- |
| WFS discovery + DescribeFeatureType with documentation | yes | no | no | client only, drops documentation | no |
| Overpass/OSM with declarative categories | yes | no | no | no | no |
| Spatial profiling (CRS, validity, bounds, plausibility) | yes | no | no | no | no |
| Paging that refuses silent truncation | yes | n/a | n/a | manual | n/a |
| Drift classification against a committed baseline | yes | no (validate only) | schema contracts at load time | no | no |
| Footprint of the core | pydantic, httpx, tenacity | large | large (loading framework) | lxml, requests, ... | pandas stack |

Sources and details: the competitive landscape notes in the Micro-Location-Scorer repository,
the reference consumer of this package.

## Roadmap

CKAN and OGC API Features connectors; GeoPackage and Shapefile in the tabular connector; a
`SemanticEnricher` implementation for cryptic provider field names; GeoParquet output.

## Development

```bash
uv sync --all-extras --all-groups
uv run ruff check . && uv run ruff format --check .
uv run mypy src
uv run pytest
uv build
```

Tests never touch the network: connector tests replay recorded responses with `respx`; the
profiler, analyzer and drift engine have property-based tests with `hypothesis`.

### Licence

MIT (see `LICENSE`). The Berlin scorer that uses this package has its own, separate licence.

### Releasing

Bump `version` in `pyproject.toml`, add a `CHANGELOG.md` entry, merge to `main`, then tag
`vX.Y.Z` (the release workflow refuses a tag that does not match the version). The workflow
builds the distribution and publishes it with PyPI trusted publishing, no API token. One-time
setup on PyPI: *Publishing → add a pending publisher*: project `opdat-schema`, owner
`towitter`, repository `opdat-schema`, workflow `release.yml`, environment `pypi`; on GitHub
create the `pypi` environment. Versions follow semantic versioning.
