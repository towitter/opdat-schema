"""Stage (i): deterministic profiling of a sample.

Everything here is pure Python on a ``RawDataset``. The same rows in any order
produce the same profile and the same fingerprint; nothing depends on the
machine, the time of day or installed extras except geometry validity, which
needs shapely and is reported as ``None`` without it.
"""

import json
import math
import re
import statistics
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, date, datetime
from importlib.metadata import PackageNotFoundError, version
from typing import Any

from opendata_schema.core import spatial
from opendata_schema.core.crs import is_projected, normalise_crs
from opendata_schema.domain.base import fingerprint
from opendata_schema.domain.errors import ProfilingError
from opendata_schema.domain.profile import (
    ColumnProfile,
    DatasetProfile,
    Pattern,
    Plausibility,
    SpatialProfile,
    ValueType,
)
from opendata_schema.domain.source import RawDataset

try:
    from opendata_schema.geo import spatial_stats as _spatial_stats
except ImportError:  # pragma: no cover - exercised when [geo] is absent
    _spatial_stats = spatial.geojson_stats

try:
    PROFILER_VERSION = version("opendata-schema")
except PackageNotFoundError:  # pragma: no cover
    PROFILER_VERSION = "0.0.0"

NULL_STRINGS = frozenset({"", "NaN", "nan", "NULL", "null", "None", "none"})
MAX_DISTINCT = 1_000
TOP_K = 10
EXAMPLES = 5
ENUM_LIMIT = 50

_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_DATETIME = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?$")
_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_URL = re.compile(r"^https?://\S+$")
_INTEGER_STRING = re.compile(r"^[+-]?\d+$")
_DECIMAL_STRING = re.compile(r"^[+-]?\d+\.\d+$")
_DECIMAL_COMMA = re.compile(r"^[+-]?(\d{1,3}(\.\d{3})+|\d+),\d+$")
_LEADING_ZERO = re.compile(r"^[+-]?0\d")


def is_null(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    return isinstance(value, str) and value.strip() in NULL_STRINGS


def value_type(value: Any) -> ValueType:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, datetime):
        return "datetime"
    if isinstance(value, date):
        return "date"
    if isinstance(value, dict | list):
        return "json"
    return "string"


def canonical_key(value: Any) -> str:
    """A stable string for counting distinct values across types."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return repr(float(value) + 0.0) if isinstance(value, float) else str(value)  # +0.0 folds -0.0 into 0.0
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, dict | list):
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return str(value)


def _string_patterns(strings: Sequence[str]) -> tuple[Pattern, ...]:
    if not strings:
        return ()
    patterns: list[Pattern] = []
    if all(_ISO_DATE.match(s) for s in strings):
        patterns.append("iso_date")
    elif all(_ISO_DATETIME.match(s) for s in strings):
        patterns.append("iso_datetime")
    if all(_INTEGER_STRING.match(s) or _DECIMAL_STRING.match(s) for s in strings):
        patterns.append("numeric_string")
        if any(_LEADING_ZERO.match(s) for s in strings if _INTEGER_STRING.match(s)):
            patterns.append("leading_zeros")
    elif all(_DECIMAL_COMMA.match(s) for s in strings):
        patterns.append("decimal_comma")
    if all(_UUID.match(s) for s in strings):
        patterns.append("uuid")
    if all(_URL.match(s) for s in strings):
        patterns.append("url")
    return tuple(patterns)


def _infer_type(types: Counter[str], patterns: tuple[Pattern, ...]) -> ValueType:
    if not types:
        return "null"
    kinds = set(types)
    if kinds <= {"integer", "number"}:
        return "number" if "number" in kinds else "integer"
    if len(kinds) == 1:
        only = kinds.pop()
        if only == "string":
            if "iso_date" in patterns:
                return "date"
            if "iso_datetime" in patterns:
                return "datetime"
            return "string"
        return only  # type: ignore[return-value]
    return "string"


def profile_column(name: str, values: Sequence[Any]) -> ColumnProfile:
    non_null = [value for value in values if not is_null(value)]
    null_count = len(values) - len(non_null)
    types: Counter[str] = Counter(value_type(value) for value in non_null)
    strings = [value.strip() for value in non_null if isinstance(value, str)]
    patterns = _string_patterns(strings) if len(strings) == len(non_null) else ()
    inferred = _infer_type(types, patterns)

    counts: Counter[str] = Counter(canonical_key(value) for value in non_null)
    distinct_keys = sorted(counts)
    top = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:TOP_K]

    numeric_stats: dict[str, Any] = {}
    if inferred in {"integer", "number"}:
        numbers = sorted(float(value) + 0.0 for value in non_null if isinstance(value, int | float))
        if numbers:
            numeric_stats = {
                "sample_min": numbers[0],
                "sample_max": numbers[-1],
                "sample_mean": math.fsum(numbers) / len(numbers),
            }
            if len(numbers) >= 2:
                q1, q2, q3 = statistics.quantiles(numbers, n=4, method="inclusive")
                numeric_stats["sample_quantiles"] = (q1, q2, q3)
    length_stats: dict[str, Any] = {}
    if strings and inferred in {"string", "date", "datetime"}:
        lengths = [len(value) for value in strings]
        length_stats = {"sample_min_length": min(lengths), "sample_max_length": max(lengths)}

    return ColumnProfile(
        name=name,
        inferred_type=inferred,
        null_count=null_count,
        null_ratio=round(null_count / len(values), 6) if values else 0.0,
        distinct_count=min(len(counts), MAX_DISTINCT),
        distinct_capped=len(counts) > MAX_DISTINCT,
        cardinality_ratio=round(len(counts) / len(non_null), 6) if non_null else 0.0,
        patterns=patterns,
        sample_top_values=tuple((key, count) for key, count in top),
        sample_values=tuple(distinct_keys[:EXAMPLES]),
        sample_distinct_values=tuple(distinct_keys[:ENUM_LIMIT]) if len(counts) <= ENUM_LIMIT else (),
        **numeric_stats,
        **length_stats,
    )


def _plausibility(bounds: tuple[float, float, float, float] | None, projected: bool | None) -> Plausibility:
    if bounds is None or projected is None:
        return "unknown"
    min_x, min_y, max_x, max_y = bounds
    degrees_like = -180 <= min_x <= max_x <= 180 and -90 <= min_y <= max_y <= 90
    if projected:
        return "mismatch" if degrees_like else "metric"
    return "degrees" if degrees_like else "mismatch"


def profile_spatial(dataset: RawDataset) -> SpatialProfile | None:
    if dataset.geometries is None:
        return None
    stats = _spatial_stats(dataset.geometries)
    crs = normalise_crs(dataset.crs)
    projected = is_projected(crs)
    present = stats.count - stats.empty
    return SpatialProfile(
        geometry_column=dataset.geometry_column or "geometry",
        crs=crs,
        is_projected=projected,
        geometry_types=stats.types,
        geometry_family=spatial.family_of(stats.types),
        empty_ratio=round(stats.empty / stats.count, 6) if stats.count else 0.0,
        invalid_ratio=None if stats.invalid is None else (round(stats.invalid / present, 6) if present else 0.0),
        sample_bounds=stats.bounds,
        coordinate_plausibility=_plausibility(stats.bounds, projected),
    )


def profile(dataset: RawDataset) -> DatasetProfile:
    """Profile every column of the dataset and its geometries, deterministically."""
    if not dataset.columns and not dataset.rows:
        raise ProfilingError("Cannot profile an empty dataset without column names")
    columns = tuple(profile_column(name, [row.get(name) for row in dataset.rows]) for name in dataset.columns)
    spatial_profile = profile_spatial(dataset)
    payload = {
        "source": dataset.source.model_dump(mode="json"),
        "row_count": len(dataset.rows),
        "total_count": dataset.total_count,
        "sampled": dataset.sampled,
        "columns": [column.model_dump(mode="json") for column in columns],
        "spatial": None if spatial_profile is None else spatial_profile.model_dump(mode="json"),
        "profiler_version": PROFILER_VERSION,
    }
    return DatasetProfile(
        source=dataset.source,
        row_count=len(dataset.rows),
        total_count=dataset.total_count,
        sampled=dataset.sampled,
        columns=columns,
        spatial=spatial_profile,
        profiled_at=datetime.now(UTC),
        profiler_version=PROFILER_VERSION,
        fingerprint=fingerprint(payload),
    )
