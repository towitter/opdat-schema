import json

from opendata_schema.connectors.wfs import parse_envelope, read_envelope
from tests.conftest import fixture_text


def test_parse_envelope_from_recorded_geoserver_response():
    envelope = parse_envelope(fixture_text("geoserver_wfs_features.json"))
    assert envelope.number_matched == 3799746 and envelope.number_returned == 20
    assert envelope.next_url is not None and "STARTINDEX=20" in envelope.next_url
    assert envelope.crs == "EPSG:25833" and not envelope.matched_unknown


def test_parse_envelope_handles_unknown_counts_and_missing_keys():
    unknown = parse_envelope('{"type":"FeatureCollection","features":[],"numberMatched":"unknown","numberReturned":0}')
    assert unknown.number_matched is None and unknown.matched_unknown and unknown.number_returned == 0
    legacy = parse_envelope('{"type":"FeatureCollection","features":[],"totalFeatures":12}')
    assert legacy.number_matched == 12 and legacy.next_url is None and legacy.crs is None


def test_read_envelope_only_reads_head_and_tail_of_large_files(tmp_path):
    features = [{"type": "Feature", "properties": {"pad": "x" * 200}, "geometry": None} for _ in range(1000)]
    payload = {"type": "FeatureCollection", "features": features, "numberMatched": 5000, "numberReturned": 1000}
    path = tmp_path / "big.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert path.stat().st_size > 128 * 1024
    envelope = read_envelope(path)
    assert envelope.number_matched == 5000 and envelope.number_returned == 1000
