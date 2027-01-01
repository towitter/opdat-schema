import json

import pytest
import respx

from opendata_schema.connectors import OverpassConnector, TagRule
from opendata_schema.geo import read_frames
from tests.conftest import fixture_text

URL = "https://overpass.example/api/interpreter"
CATEGORIES = {
    "cafe": [TagRule({"amenity": "cafe"}), TagRule({"shop": "coffee"})],
    "bar": [TagRule({"amenity": "bar"})],
    "spaeti": [TagRule({"shop": "convenience"})],
}


def test_tag_rules_render_and_match_consistently():
    rule = TagRule({"amenity": {"restaurant", "fast_food"}}, contains={"cuisine": "coffee_shop"})
    assert rule.clause() == '["amenity"~"^(fast_food|restaurant)$"]["cuisine"~"(^|;)coffee_shop(;|$)"]'
    assert rule.matches({"amenity": "fast_food", "cuisine": "pizza;coffee_shop"})
    assert not rule.matches({"amenity": "fast_food", "cuisine": "pizza; coffee_shop"})
    with pytest.raises(ValueError):
        TagRule({})


def test_query_is_generated_from_the_categories():
    connector = OverpassConnector(URL, 'area["name"="Berlin"]', CATEGORIES, timeout_seconds=90)
    query = connector.query()
    assert query.startswith('[out:json][timeout:90];area["name"="Berlin"]->.a;(')
    assert 'nwr(area.a)["amenity"="cafe"];' in query and 'nwr(area.a)["shop"="convenience"];' in query
    assert query.endswith(");out center tags;") and connector.query(25).endswith("out center tags 25;")
    assert connector.discover().layers[0].name == "cafe"
    assert [f.name for f in connector.declared()] == ["osm_type", "osm_id", "category", "lat", "lon", "name"]


def test_fetch_sample_and_download_classify_recorded_elements(tmp_path):
    connector = OverpassConnector(URL, 'area["name"="Berlin"]', CATEGORIES, keep_tags=("name", "opening_hours"))
    with respx.mock() as mock:
        route = mock.post(URL).respond(text=fixture_text("overpass_sample.json"))
        sample = connector.fetch_sample(25)
        result = connector.download(tmp_path / "places.json")

    assert (
        b"out+center+tags+25" in route.calls[0].request.content
        or b"out center tags 25" in route.calls[0].request.content
    )
    assert sample.sampled and sample.crs == "EPSG:4326" and sample.columns[-1] == "opening_hours"
    categories = {row["category"] for row in sample.rows}
    assert categories <= {"cafe", "bar", "spaeti"} and len(sample.rows) >= 20
    assert all(abs(row["lon"] - 13.4) < 0.1 and abs(row["lat"] - 52.52) < 0.1 for row in sample.rows)
    assert sample.geometries[0]["type"] == "Point"

    assert result.rows == 25 and json.loads((tmp_path / "places.json.meta.json").read_text())["crs"] == "EPSG:4326"
    full = connector.read_file(tmp_path / "places.json")
    assert not full.sampled and len(full.rows) == len(sample.rows)

    (frame,) = list(read_frames(connector, tmp_path / "places.json"))
    assert frame.crs.to_epsg() == 4326 and set(frame.columns) >= {"osm_id", "category", "name", "geometry"}
    assert frame.geometry.geom_type.eq("Point").all()
