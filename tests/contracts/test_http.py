import json
from datetime import UTC, datetime

import httpx
import pytest
import respx

from opendata_schema.connectors import HttpOptions, WfsConnector
from opendata_schema.connectors.http import Http, parse_retry_after, validators_path
from opendata_schema.domain.errors import SourceUnavailableError
from tests.conftest import LAYER, WFS_URL

URL = "https://files.example/data.csv"
FAST = HttpOptions(retries=3, backoff_seconds=0.001)


def test_parse_retry_after_accepts_seconds_and_http_dates():
    now = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
    assert parse_retry_after("5") == 5.0
    assert parse_retry_after("Thu, 01 Jan 2027 12:00:30 GMT", now=now) == 30.0
    assert parse_retry_after("Thu, 01 Jan 2027 11:00:00 GMT", now=now) == 0.0
    assert parse_retry_after(None) is None and parse_retry_after("soon") is None


def test_retry_after_is_honoured_before_the_retry(tmp_path):
    with respx.mock() as mock:
        route = mock.get(URL).mock(
            side_effect=[httpx.Response(429, headers={"Retry-After": "0"}), httpx.Response(200, text="a,b\n1,2\n")]
        )
        downloaded = Http(FAST).download("GET", URL, tmp_path / "data.csv")
    assert route.call_count == 2 and downloaded.bytes == 8 and not downloaded.unchanged


def test_conditional_download_keeps_the_file_on_304(tmp_path):
    target = tmp_path / "data.csv"
    with respx.mock() as mock:
        mock.get(URL).respond(
            text="a,b\n1,2\n", headers={"ETag": '"v1"', "Last-Modified": "Mon, 01 Jan 2024 00:00:00 GMT"}
        )
        first = Http(FAST).download("GET", URL, target)
        assert first.etag == '"v1"' and json.loads(validators_path(target).read_text())["etag"] == '"v1"'

        route = mock.get(URL).respond(304)
        second = Http(FAST).download("GET", URL, target)
        sent = route.calls.last.request.headers
        assert sent["If-None-Match"] == '"v1"' and sent["If-Modified-Since"].startswith("Mon, 01 Jan 2024")
    assert second.unchanged and second.bytes == 8 and target.read_text() == "a,b\n1,2\n"

    with respx.mock() as mock:
        route = mock.get(URL).respond(text="a,b\n3,4\n")  # no validators any more
        third = Http(FAST).download("GET", URL, target, conditional=False)
        assert "If-None-Match" not in route.calls.last.request.headers
    assert not third.unchanged and target.read_text() == "a,b\n3,4\n" and not validators_path(target).exists()


def test_http_options_can_disable_conditional_requests(tmp_path):
    target = tmp_path / "data.csv"
    validators_path(target).write_text(json.dumps({"etag": '"x"'}))
    target.write_text("old")
    with respx.mock() as mock:
        route = mock.get(URL).respond(text="new")
        Http(HttpOptions(retries=1, conditional=False)).download("GET", URL, target)
    assert "If-None-Match" not in route.calls.last.request.headers and target.read_text() == "new"


def test_server_error_after_retries_is_reported():
    with respx.mock() as mock:
        mock.get(URL).mock(return_value=httpx.Response(503, headers={"Retry-After": "0"}))
        with pytest.raises(SourceUnavailableError, match="503"):
            Http(FAST).get_text(URL)


def test_wfs_download_returns_unchanged_when_the_first_page_is_not_modified(tmp_path, wfs_fixtures):
    raw = tmp_path / "noise.geojson"
    with respx.mock(assert_all_called=False) as mock:
        mock.get(WFS_URL, params__contains={"request": "GetCapabilities"}).respond(text=wfs_fixtures["capabilities"])
        mock.get(WFS_URL, params__contains={"request": "DescribeFeatureType"}).respond(text=wfs_fixtures["describe"])
        mock.get(WFS_URL, params__contains={"request": "GetFeature", "count": "1"}).respond(
            text=wfs_fixtures["features"]
        )
        page = {
            "type": "FeatureCollection",
            "features": [{"type": "Feature", "geometry": None, "properties": {"importid": 1}}],
            "numberMatched": 1,
            "numberReturned": 1,
        }
        mock.get(WFS_URL, params__contains={"request": "GetFeature", "outputFormat": "application/json"}).respond(
            json=page, headers={"ETag": '"page-1"'}
        )
        connector = WfsConnector(WFS_URL, LAYER, http=FAST)
        first = connector.download(raw)
        assert first.rows == 1 and not first.unchanged and validators_path(raw).is_file()

        mock.get(WFS_URL, params__contains={"request": "GetFeature", "outputFormat": "application/json"}).respond(304)
        second = connector.download(raw)
    assert second.unchanged and second.rows == 1 and second.paths == first.paths
    assert "HTTP 304" in second.notes[0] and raw.is_file()
