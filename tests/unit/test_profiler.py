import random

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from opendata_schema.core import spatial
from opendata_schema.core.profiler import canonical_key, is_null, profile, profile_column
from opendata_schema.domain.errors import ProfilingError
from opendata_schema.domain.source import RawDataset, SourceRef

SOURCE = SourceRef(kind="memory", endpoint="memory://")


def dataset(rows, **kwargs):
    return RawDataset(source=SOURCE, rows=rows, sampled=False, **kwargs)


def test_column_types_and_patterns():
    assert profile_column("i", [1, 2, 3]).inferred_type == "integer"
    assert profile_column("n", [1, 2.5]).inferred_type == "number"
    assert profile_column("b", [True, False]).inferred_type == "boolean"
    assert profile_column("d", ["2024-01-05", "2024-02-10"]).inferred_type == "date"
    assert profile_column("t", ["2024-01-05T10:00:00Z"]).inferred_type == "datetime"
    assert profile_column("j", [{"a": 1}, [1]]).inferred_type == "json"
    assert profile_column("m", [1, "a"]).inferred_type == "string"
    assert profile_column("empty", [None, "NaN", "", "null"]).inferred_type == "null"

    numeric = profile_column("code", ["01067", "10115"])
    assert numeric.inferred_type == "string"
    assert set(numeric.patterns) == {"numeric_string", "leading_zeros"}
    assert profile_column("price", ["1.234,50", "99,90"]).patterns == ("decimal_comma",)
    assert "uuid" in profile_column("u", ["123e4567-e89b-12d3-a456-426614174000"]).patterns
    assert "url" in profile_column("w", ["https://example.org/x"]).patterns


def test_sample_statistics_and_distinct_values():
    column = profile_column("v", [3, 1, 2, 2, None])
    assert column.null_count == 1 and column.null_ratio == 0.2
    assert column.distinct_count == 3 and column.cardinality_ratio == 0.75
    assert (column.sample_min, column.sample_max, column.sample_mean) == (1.0, 3.0, 2.0)
    assert column.sample_quantiles == (1.75, 2.0, 2.25)
    assert column.sample_top_values[0] == ("2", 2)
    assert column.sample_distinct_values == ("1", "2", "3")
    text = profile_column("s", ["ab", "abcd"])
    assert (text.sample_min_length, text.sample_max_length) == (2, 4)


def test_null_detection_and_canonical_keys():
    assert is_null(float("nan")) and is_null(" ") and is_null("None") and not is_null("NA")
    assert (
        canonical_key(True) == "true"
        and canonical_key(1.0) == "1.0"
        and canonical_key({"b": 1, "a": 2}) == '{"a":2,"b":1}'
    )


@settings(max_examples=60, deadline=None)
@given(
    st.lists(
        st.fixed_dictionaries(
            {
                "a": st.one_of(st.none(), st.integers(-1000, 1000)),
                "b": st.one_of(st.none(), st.floats(allow_nan=False, allow_infinity=False, width=32)),
                "c": st.one_of(st.none(), st.text(max_size=6)),
            }
        ),
        max_size=40,
    )
)
def test_fingerprint_is_independent_of_row_order(rows):
    shuffled = list(rows)
    random.Random(7).shuffle(shuffled)
    first = profile(dataset(rows, columns=("a", "b", "c")))
    second = profile(dataset(shuffled, columns=("a", "b", "c")))
    assert first.fingerprint == second.fingerprint
    assert [c.inferred_type for c in first.columns] == [c.inferred_type for c in second.columns]


def test_spatial_profile_with_shapely():
    rows = [{"v": 1}, {"v": 2}, {"v": 3}]
    geometries = [
        {"type": "Point", "coordinates": [383400.0, 5818700.0]},
        {"type": "Point", "coordinates": [383500.0, 5818800.0]},
        {"type": "Polygon", "coordinates": [[[0, 0], [1, 1], [1, 0], [0, 1], [0, 0]]]},  # bow-tie: invalid
    ]
    result = profile(dataset(rows, geometries=geometries, crs="urn:ogc:def:crs:EPSG::25833", geometry_column="geom"))
    assert result.spatial is not None
    assert result.spatial.crs == "EPSG:25833" and result.spatial.is_projected is True
    assert result.spatial.geometry_types == {"Point": 2, "Polygon": 1}
    assert result.spatial.geometry_family == "mixed"
    assert result.spatial.invalid_ratio == pytest.approx(1 / 3)
    assert result.spatial.coordinate_plausibility == "metric"
    assert result.spatial.sample_bounds == (0.0, 0.0, 383500.0, 5818800.0)


def test_spatial_plausibility_flags_degrees_in_a_projected_crs():
    geometries = [{"type": "Point", "coordinates": [13.4, 52.5]}]
    mismatch = profile(dataset([{"v": 1}], geometries=geometries, crs="EPSG:25833"))
    degrees = profile(dataset([{"v": 1}], geometries=geometries, crs="EPSG:4326"))
    unknown = profile(dataset([{"v": 1}], geometries=geometries, crs=None))
    assert mismatch.spatial.coordinate_plausibility == "mismatch"
    assert degrees.spatial.coordinate_plausibility == "degrees" and degrees.spatial.geometry_family == "point"
    assert unknown.spatial.coordinate_plausibility == "unknown" and unknown.spatial.is_projected is None


def test_geojson_fallback_statistics_do_not_need_shapely():
    stats = spatial.geojson_stats(
        [
            {"type": "LineString", "coordinates": [[0, 0], [2, 3]]},
            {"type": "MultiPolygon", "coordinates": []},
            None,
        ]
    )
    assert stats.types == {"LineString": 1, "MultiPolygon": 1}
    assert stats.empty == 2 and stats.invalid is None and stats.bounds == (0.0, 0.0, 2.0, 3.0)
    assert spatial.family_of(["LineString"]) == "line" and spatial.family_of([]) == "none"


def test_empty_dataset_without_columns_is_rejected():
    with pytest.raises(ProfilingError):
        profile(dataset([]))
    empty = profile(dataset([], columns=("a",)))
    assert empty.columns[0].inferred_type == "null" and empty.row_count == 0
