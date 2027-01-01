# opdat-schema: architecture and design reference

This is the English working version of the design document the package was built from. Where the
implementation deviates from the original intent, the deviation and its reason are stated.

## 1. Context and goal

A standalone Python package, published on PyPI, for the continuous integration of publicly
available data (open data). The Berlin Micro-Location-Scorer is only a **reference implementation**
that depends on the package like any other consumer.

The core pipeline has three stages:

1. **Data profiling**: deterministic capture of statistical and spatial facts.
2. **Structure analysis and drift detection**: derivation of a typed data structure and comparison
   with a stored baseline.
3. **Schema emission**: lossless output in standardised target formats.

## 2. Positioning: why not just `dlt` or `frictionless`?

Generic ETL and schema tools (`dlt`, `PyAirbyte`, Frictionless Framework, `pandera`,
`ydata-profiling`) already cover standard CSV/JSON/REST sources. This package targets the poorly
served gaps of the open-data world:

- **Government and geo open data**: first-class WFS (GetCapabilities, DescribeFeatureType, paging,
  sampling), Overpass/OSM and, on the roadmap, OGC API Features and CKAN, including CRS/EPSG checks,
  geometry types and bounding boxes.
- **Zero-bloat schema-as-code and drift detection**: no heavyweight pipeline framework but a lean,
  `uv`-compatible module that produces reproducible schema artefacts and clear breaking/non-breaking
  diffs.
- **Deterministic core plus an optional semantic hook**: 100 % deterministic profiling as the
  basis; an optional `SemanticEnricher` protocol allows later LLM mapping of cryptic authority field
  names (`str_den`, `kronedurch`) without making the core depend on it.

## 3. Architecture: ports and adapters

Network I/O, statistical profiling and schema generation never touch each other directly. The
layers communicate only through immutable, strictly typed models (pydantic v2, `frozen=True`,
`extra="forbid"`) and `typing.Protocol` interfaces, never through inheritance hierarchies.

### Layer 1: connectors (ingestion and discovery)

Responsible for protocols, retries, paging and sampling.

- **WFS**: reads GetCapabilities and DescribeFeatureType first, recognises layers and loads a sample
  (`count=500`) for profiling instead of whole multi-hundred-megabyte files. Full downloads follow
  the server's `next` links, fall back to `count`/`startIndex`, and stop only when the returned
  feature counts add up to `numberMatched`; otherwise `TruncatedResponseError`. Every download
  writes a `.meta.json` sidecar with CRS, counts, pages and timestamps.
- **Overpass**: encapsulates the query generation from declarative `TagRule`s, classification of
  the elements with the same rules, and normalisation to rows (`osm_type`, `osm_id`, `category`,
  `lat`, `lon`, kept tags).
- **Tabular**: local or remote CSV (delimiter sniffing, UTF-8 then cp1252), JSON arrays, GeoJSON,
  Parquet, Excel sheets; optionally one member of a zip archive, decimal-comma numbers, point
  geometries built from two coordinate columns, a header row below title lines, null markers and
  column renames.
- **Join**: attaches the columns of a tabular source to the features of any geodata connector
  through a shared key (statistics per area code + area polygons) and presents them as one source.
- **GTFS departures**: resolves the trips of one service day from the calendar files and streams
  `stop_times.txt` once to count the departures per stop in a time window.
- **Raster**: reads single-band GeoTIFFs (one file, or several aligned files in a zip) into the row
  model: one point per cell that holds a value, one column per raster. A raster is then profiled,
  drift-checked and consumed like a point dataset; resampling and reprojection are out of scope.

Downloads are conditional: validators (ETag/Last-Modified) of the previous download are stored
in a `.http.json` sidecar and a 304 keeps the files; `Retry-After` is honoured on 429/503.

### Layer 2, stage (i): profiler (pure computation, no I/O)

Takes a `RawDataset` (rows as dicts plus optional geometries) and produces a deterministic,
serialisable `DatasetProfile`:

- **Tabular**: type distribution, null ratios, cardinality, sample quantiles, format patterns
  (ISO dates, German decimal commas, leading zeros, UUIDs, URLs).
- **Geospatial**: CRS/EPSG code, geometry types and family, empty and invalid ratios, sample
  bounds, plausibility check (degrees versus metric coordinates against the declared CRS).

*Deviation*: the exchange object is a plain dataclass of Python values, not a `pyarrow.Table`.
Profiling is sample-based, so the core needs neither numpy nor pyarrow; geometry validity needs
shapely and is reported as `None` without the `[geo]` extra.

### Layer 3, stage (ii): structure analyzer and drift detector (pure computation)

Turns the profile, together with a declared schema when the source offers one, into an
`InferredStructure`: primary-key candidates, required versus nullable, categorical versus free
text, geometry family and CRS, with a recommendation to reproject geographic data for metric
analysis. `diff(baseline, current) -> SchemaDiff` classifies every change as `info`, `warning` or
`breaking` (table in the README). The structure fingerprint covers structure only, never sample
statistics.

### Layer 4, stage (iii): schema emitters

- JSON Schema (draft 2020-12)
- JSON source manifest for a consumer's own dataset catalog

- Frictionless Table Schema (JSON; the frictionless library itself is not a dependency)
- Pandera `DataFrameSchema` as Python source (`build()` returns the live object with the
  `pandera` extra)
- Pydantic v2 model module as Python source (`build()` returns the live class)

The manifest is JSON rather than TOML because the standard library cannot write TOML.

## 4. Package layout (`src/` layout)

```
opdat-schema/
├── src/opdat_schema/
│   ├── py.typed
│   ├── domain/        base, source, profile, structure, report, errors, ports
│   ├── connectors/    http, wfs, overpass, tabular, join, gtfs, raster
│   ├── core/          profiler, analyzer, drift, crs, spatial, timing
│   ├── emitters/      json_schema, table_schema, manifest, pandera, pydantic_code
│   ├── geo.py         [geo] extra: shapely statistics, GeoDataFrame reader
│   ├── testing.py     InMemoryConnector for consumers' tests
│   ├── pipeline.py    integrate(), check()
│   └── cli.py         typer CLI: discover | integrate | diff
├── tests/
│   ├── unit/          property-based tests (hypothesis) for profiler, analyzer, drift
│   ├── contracts/     protocol conformance; recorded WFS/Overpass responses replayed with respx
│   └── fixtures/
├── .github/workflows/ ci.yml (matrix 3.11-3.13), release.yml (PyPI trusted publishing on tags v*)
└── pyproject.toml
```

## 5. Core interfaces (`domain/ports.py`)

```python
@runtime_checkable
class SourceConnector(Protocol):
    raw_format: str  # read-only property
    source: SourceRef  # read-only property

    def discover(self) -> Discovery: ...
    def declared(self) -> list[FieldSpec] | None: ...
    def fetch_sample(self, limit: int = 500) -> RawDataset: ...
    def download(self, path: Path) -> DownloadResult: ...
    def raw_paths(self, path: Path) -> list[Path]: ...


@runtime_checkable
class SchemaEmitter(Protocol):
    format_name: str

    def emit(self, structure: InferredStructure) -> str: ...


@runtime_checkable
class SemanticEnricher(Protocol):
    def enrich(self, profile: DatasetProfile, structure: InferredStructure) -> InferredStructure: ...
```

## 6. Technical quality standards

- **Dependencies** (`uv`, optional extras): core `pydantic`, `httpx`, `tenacity`; `[geo]`
  `shapely`, `pyproj`, `pyogrio`, `geopandas`; `[cli]` `typer`. Pure tabular users never install
  GDAL.
- **Typing and linting**: `mypy --strict`, `ruff check`, `ruff format`, `py.typed`.
- **Testing**: `pytest` with `respx` for deterministic, offline connector tests against recorded
  responses; `hypothesis` for the profiler (row-order invariance, null-only columns, mixed types,
  decimal commas); contract tests that every connector and emitter satisfies its protocol.
- **Errors**: `AdapterError` with `SourceUnavailableError`, `DiscoveryError`, `ProfilingError`,
  `UnsupportedCRSError`, `TruncatedResponseError`, `SchemaDriftError`.
- **CI/CD**: GitHub Actions matrix for Python 3.11 to 3.13; release to PyPI through trusted
  publishing (OIDC) on tags `opdat-schema-v*`; semantic versioning.

## 7. Integration into the reference application

- The package contains **no** Berlin-specific code; the recorded Berlin responses in the test
  fixtures are named after the server software (GeoServer) and used only as representative samples.
- The Micro-Location-Scorer depends on `opdat-schema[geo]` and keeps only declarative source
  configurations (connectors with URLs, layers and tag rules, plus which columns to keep), its
  scoring logic, and the committed structure baselines in `data/baselines/`. Its pipeline runs
  `integrate` before every download and stops on breaking drift.
