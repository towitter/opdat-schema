import json
import zipfile

import pytest
import respx

from opdat_schema import check, integrate
from opdat_schema.connectors import GtfsDeparturesConnector
from opdat_schema.domain.errors import DiscoveryError
from opdat_schema.domain.ports import SourceConnector
from opdat_schema.geo import read_frames

# Tuesdays in the feed period: 2027-01-05 (a holiday timetable: service WK is removed) and 2027-01-12.
FEED = {
    "stops.txt": (
        "stop_id,stop_name,stop_lat,stop_lon,location_type,parent_station\n"
        'A,"Main St, north",52.50,13.40,0,S\n'
        "B,Park,52.51,13.41,,\n"
        "C,Terminus,52.52,13.42,0,\n"
        "S,Main St station,52.50,13.40,1,\n"
    ),
    "calendar.txt": (
        "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
        "WK,1,1,1,1,1,0,0,20270104,20270117\n"
        "SA,0,0,0,0,0,1,0,20270104,20270117\n"
    ),
    "calendar_dates.txt": "service_id,date,exception_type\nWK,20270105,2\nHOL,20270105,1\n",
    "trips.txt": ("route_id,service_id,trip_id\nR1,WK,t1\nR1,WK,t2\nR1,WK,t3\nR1,SA,s1\nR1,HOL,h1\n"),
    "stop_times.txt": (
        "trip_id,stop_id,stop_sequence,arrival_time,departure_time\n"
        "t1,A,1,07:00:00,07:00:00\n"  # counted: the window is half-open at its end
        "t1,B,2,07:10:00,07:10:00\n"
        "t1,C,3,07:20:00,07:20:00\n"  # last stop of the trip: not a departure
        "t2,A,1,08:30:00,08:30:00\n"
        "t2,B,2,08:40:00,\n"  # empty departure_time falls back to arrival_time
        "t2,C,3,08:50:00,08:50:00\n"
        "t3,C,1,06:50:00,06:50:00\n"  # before the window
        "t3,B,2,09:00:00,09:00:00\n"  # exactly at the end: outside
        "t3,A,3,09:10:00,09:10:00\n"
        "s1,A,1,07:30:00,07:30:00\n"  # Saturday service
        "s1,B,2,07:40:00,07:40:00\n"
        "h1,A,1,07:30:00,07:30:00\n"  # holiday service: only on 2027-01-05
        "h1,B,2,31:00:00,31:00:00\n"
    ),
}


def _feed(path, members=FEED):
    with zipfile.ZipFile(path, "w") as archive:
        for name, text in members.items():
            archive.writestr(name, text)
    return path


def test_departures_on_the_busiest_weekday(tmp_path):
    connector = GtfsDeparturesConnector(_feed(tmp_path / "feed.zip"))

    assert isinstance(connector, SourceConnector) and connector.raw_format == "gtfs"
    assert connector.source.kind == "gtfs" and connector.source.query == "departures 07:00-09:00 on busiest tuesday"
    dataset = connector.fetch_sample()
    assert connector.last_service_date.isoformat() == "2027-01-12"  # three trips; the holiday Tuesday has one
    assert dataset.columns == ("stop_id", "stop_name", "parent_station", "departures", "departures_per_hour")
    assert dataset.rows == [
        {
            "stop_id": "A",
            "stop_name": "Main St, north",
            "parent_station": "S",
            "departures": 2,
            "departures_per_hour": 1.0,
        },
        {"stop_id": "B", "stop_name": "Park", "parent_station": None, "departures": 2, "departures_per_hour": 1.0},
        {"stop_id": "C", "stop_name": "Terminus", "parent_station": None, "departures": 0, "departures_per_hour": 0.0},
    ]
    assert dataset.geometries[0] == {"type": "Point", "coordinates": [13.40, 52.50]} and dataset.crs == "OGC:CRS84"
    assert dataset.total_count == 3 and not dataset.sampled
    limited = connector.fetch_sample(2)
    assert len(limited) == 2 and limited.sampled and limited.total_count == 3
    assert connector.discover().total_count == 3

    result = check(integrate(connector))
    assert result.structure.geometry_family == "point" and result.structure.crs == "OGC:CRS84"
    assert result.structure.field("departures").role == "measure"


def test_fixed_date_other_weekday_and_window(tmp_path):
    feed = _feed(tmp_path / "feed.zip")
    holiday = GtfsDeparturesConnector(feed, service_date="2027-01-05")
    assert [row["departures"] for row in holiday.fetch_sample().rows] == [1, 0, 0]  # only h1 runs; B is its last stop
    assert holiday.source.query == "departures 07:00-09:00 on 2027-01-05"

    saturday = GtfsDeparturesConnector(feed, weekday="Saturday")
    assert [row["departures"] for row in saturday.fetch_sample().rows] == [1, 0, 0]
    assert saturday.last_service_date.isoformat() == "2027-01-09"

    early = GtfsDeparturesConnector(feed, window=("06:00", "07:00"))
    rows = {row["stop_id"]: row for row in early.fetch_sample().rows}
    assert rows["C"]["departures"] == 1 and rows["A"]["departures"] == 0 and rows["C"]["departures_per_hour"] == 1.0


def test_download_writes_the_feed_and_the_service_day(tmp_path):
    feed = _feed(tmp_path / "feed.zip")
    connector = GtfsDeparturesConnector(feed)
    result = connector.download(tmp_path / "raw" / "gtfs.zip")
    assert result.rows == 3 and result.notes == ()
    meta = json.loads((tmp_path / "raw" / "gtfs.zip.meta.json").read_text(encoding="utf-8"))
    assert meta["service_date"] == "2027-01-12" and meta["window"] == ["07:00", "09:00"]
    (frame,) = list(read_frames(connector, tmp_path / "raw" / "gtfs.zip"))
    assert frame["departures"].tolist() == [2, 2, 0] and frame.crs.to_string() == "OGC:CRS84"
    assert frame.geometry.x.tolist() == [13.40, 13.41, 13.42]


def test_remote_feed(tmp_path):
    payload = _feed(tmp_path / "feed.zip").read_bytes()
    with respx.mock() as mock:
        mock.get("https://transit.example/gtfs.zip").respond(content=payload)
        connector = GtfsDeparturesConnector("https://transit.example/gtfs.zip")
        assert connector.discover().total_count is None
        assert len(connector.fetch_sample()) == 3
        assert connector.download(tmp_path / "copy.zip").rows == 3


def test_invalid_options_and_feeds(tmp_path):
    feed = _feed(tmp_path / "feed.zip")
    for options, message in [
        ({"window": ("09:00", "07:00")}, "end after it starts"),
        ({"window": ("7 am", "09:00")}, "window times"),
        ({"weekday": "someday"}, "weekday must be"),
        ({"service_date": "12.01.2027"}, "service_date must look like"),
    ]:
        with pytest.raises(DiscoveryError, match=message):
            GtfsDeparturesConnector(feed, **options)
    with pytest.raises(DiscoveryError, match="no service runs"):
        GtfsDeparturesConnector(feed, service_date="2028-01-04").fetch_sample()
    without_times = _feed(tmp_path / "broken.zip", {k: v for k, v in FEED.items() if k != "stop_times.txt"})
    with pytest.raises(DiscoveryError, match="stop_times.txt is missing"):
        GtfsDeparturesConnector(without_times).fetch_sample()
    (tmp_path / "plain.zip").write_bytes(b"not a zip")
    with pytest.raises(DiscoveryError, match="not a zip archive"):
        GtfsDeparturesConnector(tmp_path / "plain.zip").fetch_sample()
