# Changelog

All notable changes to `opendata-schema` are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow semantic versioning.

## [0.1.0] - unreleased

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
- Typer CLI (`opendata-schema discover | integrate | diff`), `py.typed`, strict typing, offline test
  suite (respx, hypothesis, protocol contracts).
