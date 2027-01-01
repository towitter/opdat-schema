import json

import httpx
import pytest
import respx

from opendata_schema.connectors import HttpOptions, WfsConnector
from opendata_schema.domain.errors import DiscoveryError, SourceUnavailableError, TruncatedResponseError
from tests.conftest import LAYER, WFS_URL


def _collection(features, matched, returned=None, next_url=None):
    payload = {
        "type": "FeatureCollection",
        "features": features,
        "numberMatched": matched,
        "numberReturned": len(features) if returned is None else returned,
        "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:EPSG::25833"}},
    }
    if next_url:
        payload["links"] = [{"rel": "next", "type": "application/json", "href": next_url}]
    return payload


def _feature(index):
    return {
        "type": "Feature",
        "id": f"f.{index}",
        "geometry": {"type": "Point", "coordinates": [383400 + index, 5818700]},
        "properties": {"importid": index, "str_den": 50.0 + index},
    }


@pytest.fixture
def mocked_wfs(wfs_fixtures):
    with respx.mock(assert_all_called=False) as mock:
        mock.get(WFS_URL, params__contains={"request": "GetCapabilities"}).respond(text=wfs_fixtures["capabilities"])
        mock.get(WFS_URL, params__contains={"request": "DescribeFeatureType"}).respond(text=wfs_fixtures["describe"])
        mock.get(WFS_URL, params__contains={"request": "GetFeature", "count": "1"}).respond(
            text=wfs_fixtures["features"]
        )
        mock.get(WFS_URL, params__contains={"request": "GetFeature", "count": "20"}).respond(
            text=wfs_fixtures["features"]
        )
        yield mock


def test_discover_reads_capabilities_and_probes_the_count(mocked_wfs):
    connector = WfsConnector(WFS_URL, LAYER, http=HttpOptions(user_agent="test/1"))
    discovery = connector.discover()
    assert discovery.title == "Strategische Lärmkarten 2022 (Umweltatlas)"
    assert LAYER in [layer.name for layer in discovery.layers] and len(discovery.layers) > 5
    assert discovery.crs == "EPSG:25833" and discovery.total_count == 3799746
    assert "application/json" in discovery.output_formats
    assert discovery.supports_paging is True and discovery.count_default == 1_000_000
    assert any("CountDefault=1,000,000" in note for note in discovery.notes)
    sent = mocked_wfs.calls[0].request
    assert sent.headers["User-Agent"] == "test/1"


def test_unknown_layer_lists_similar_names(mocked_wfs):
    with pytest.raises(DiscoveryError, match="similar: .*aa_fp_gesamt2022"):
        WfsConnector(WFS_URL, "ua_stratlaerm_2022:aa_fp_gesamt").discover()


def test_declared_fields_carry_types_nullability_and_documentation(mocked_wfs):
    fields = {field.name: field for field in WfsConnector(WFS_URL, LAYER).declared()}
    assert fields["importid"].type == "integer" and fields["importid"].required and not fields["importid"].nullable
    assert (
        fields["str_den"].type == "number"
        and fields["str_den"].nullable
        and "Lärmindex" in fields["str_den"].description
    )
    geometry = [field for field in fields.values() if field.role == "geometry"]
    assert len(geometry) == 1 and geometry[0].declared_type.startswith("gml:")


def test_fetch_sample_returns_rows_geometries_and_crs(mocked_wfs):
    sample = WfsConnector(WFS_URL, LAYER).fetch_sample(20)
    assert len(sample) == 20 and sample.sampled and sample.total_count == 3799746
    assert sample.crs == "EPSG:25833" and sample.geometries[0]["type"] == "Point"
    assert {"importid", "str_den", "ges_den"} <= set(sample.columns)


def test_download_follows_next_links_until_number_matched(mocked_wfs, tmp_path):
    page2 = f"{WFS_URL}?REQUEST=GetFeature&STARTINDEX=3"
    mocked_wfs.get(WFS_URL, params__contains={"request": "GetFeature", "count": "3"}).respond(
        json=_collection([_feature(i) for i in range(3)], matched=5, next_url=page2)
    )
    mocked_wfs.get(page2).respond(json=_collection([_feature(i) for i in range(3, 5)], matched=5))

    result = WfsConnector(WFS_URL, LAYER, page_size=3).download(tmp_path / "noise.geojson")

    assert result.rows == 5 and result.pages == 2 and result.crs == "EPSG:25833"
    assert [p.split("\\")[-1].split("/")[-1] for p in result.paths] == ["noise.geojson", "noise.part001.geojson"]
    meta = json.loads((tmp_path / "noise.geojson.meta.json").read_text(encoding="utf-8"))
    assert meta["rows"] == 5 and meta["number_matched"] == 5 and meta["crs"] == "EPSG:25833"
    first_request = [call.request for call in mocked_wfs.calls if b"count=3" in call.request.url.query][0]
    assert b"sortBy=importid" in first_request.url.query


def test_download_pages_by_start_index_without_next_links(mocked_wfs, tmp_path):
    mocked_wfs.get(WFS_URL, params__contains={"request": "GetFeature", "count": "3", "startIndex": "0"}).respond(
        json=_collection([_feature(i) for i in range(3)], matched=5)
    )
    mocked_wfs.get(WFS_URL, params__contains={"request": "GetFeature", "count": "3", "startIndex": "3"}).respond(
        json=_collection([_feature(i) for i in range(3, 5)], matched=5)
    )
    result = WfsConnector(WFS_URL, LAYER, page_size=3).download(tmp_path / "noise.geojson")
    assert result.rows == 5 and result.pages == 2


def test_download_refuses_silently_truncated_responses(mocked_wfs, tmp_path):
    mocked_wfs.get(WFS_URL, params__contains={"request": "GetFeature", "outputFormat": "application/json"}).respond(
        json=_collection([_feature(i) for i in range(3)], matched=5)
    )
    with pytest.raises(TruncatedResponseError, match="3 of 5"):
        WfsConnector(WFS_URL, LAYER).download(tmp_path / "noise.geojson")
    assert not (tmp_path / "noise.geojson.meta.json").exists()


def test_server_errors_are_retried_then_reported():
    with respx.mock() as mock:
        route = mock.get(WFS_URL).mock(side_effect=[httpx.Response(503), httpx.Response(503), httpx.Response(503)])
        connector = WfsConnector(WFS_URL, LAYER, http=HttpOptions(retries=3, backoff_seconds=0.001))
        with pytest.raises(SourceUnavailableError, match="503"):
            connector.discover()
        assert route.call_count == 3
