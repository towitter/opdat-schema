"""Stage (i): the deterministic facts about a dataset sample."""

from datetime import datetime
from typing import Literal

from opendata_schema.domain.base import SCHEMA_VERSION, Model
from opendata_schema.domain.source import SourceRef

ValueType = Literal["integer", "number", "boolean", "date", "datetime", "string", "json", "null"]
Pattern = Literal["iso_date", "iso_datetime", "decimal_comma", "numeric_string", "leading_zeros", "uuid", "url"]
GeometryFamily = Literal["point", "line", "polygon", "mixed", "none"]
Plausibility = Literal["degrees", "metric", "mismatch", "unknown"]


class ColumnProfile(Model):
    name: str
    inferred_type: ValueType
    null_count: int
    null_ratio: float
    distinct_count: int
    distinct_capped: bool
    cardinality_ratio: float
    patterns: tuple[Pattern, ...] = ()
    # Sample statistics: descriptive only, never part of a structure baseline.
    sample_min: float | None = None
    sample_max: float | None = None
    sample_mean: float | None = None
    sample_quantiles: tuple[float, float, float] | None = None
    sample_min_length: int | None = None
    sample_max_length: int | None = None
    sample_top_values: tuple[tuple[str, int], ...] = ()
    sample_values: tuple[str, ...] = ()
    sample_distinct_values: tuple[str, ...] = ()  # all distinct values when there are few; empty otherwise


class SpatialProfile(Model):
    geometry_column: str
    crs: str | None
    is_projected: bool | None
    geometry_types: dict[str, int]
    geometry_family: GeometryFamily
    empty_ratio: float
    invalid_ratio: float | None
    sample_bounds: tuple[float, float, float, float] | None
    coordinate_plausibility: Plausibility


class DatasetProfile(Model):
    schema_version: int = SCHEMA_VERSION
    source: SourceRef
    row_count: int
    total_count: int | None
    sampled: bool
    columns: tuple[ColumnProfile, ...]
    spatial: SpatialProfile | None
    profiled_at: datetime
    profiler_version: str
    fingerprint: str

    def column(self, name: str) -> ColumnProfile:
        for column in self.columns:
            if column.name == name:
                return column
        raise KeyError(name)
