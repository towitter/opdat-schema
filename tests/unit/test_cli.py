import json

from typer.testing import CliRunner

from opdat_schema.cli import app
from tests.conftest import FIXTURES

runner = CliRunner()


def test_integrate_a_local_csv_and_emit_schemas(tmp_path):
    result = runner.invoke(
        app,
        [
            "integrate",
            str(FIXTURES / "decimal_comma.csv"),
            "--emit",
            "json-schema",
            "--emit",
            "manifest",
            "--out",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "discover" in result.output and "profile" in result.output and "total" in result.output
    structure = json.loads((tmp_path / "decimal_comma.structure.json").read_text(encoding="utf-8"))
    assert [f["name"] for f in structure["fields"]] == ["id", "name", "price", "postcode", "updated"]
    assert (tmp_path / "decimal_comma.json-schema.json").is_file()
    assert (tmp_path / "decimal_comma.manifest.json").is_file()


def test_integrate_a_zip_member_with_point_columns(tmp_path):
    import zipfile

    archive = tmp_path / "feed.zip"
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr("stops.txt", "stop_id;lat;lon\nA;52,5;13,4\nB;52,6;13,5\n")
    options = ["--member", "stops.txt", "--decimal", ",", "--point-columns", "lon,lat", "--out", str(tmp_path)]
    result = runner.invoke(app, ["integrate", str(archive), *options])
    assert result.exit_code == 0, result.output
    structure = json.loads((tmp_path / "stops.structure.json").read_text(encoding="utf-8"))
    assert structure["geometry_family"] == "point" and structure["crs"] == "OGC:CRS84"
    assert {f["name"]: f["type"] for f in structure["fields"]}["lat"] == "number"

    bad = runner.invoke(app, ["discover", str(archive), "--member", "stops.txt", "--point-columns", "lon"])
    assert bad.exit_code != 0 and "x,y" in bad.output


def test_diff_exits_2_on_breaking_change(tmp_path):
    first = runner.invoke(app, ["integrate", str(FIXTURES / "decimal_comma.csv"), "--out", str(tmp_path / "a")])
    assert first.exit_code == 0, first.output
    baseline = tmp_path / "a" / "decimal_comma.structure.json"
    edited = json.loads(baseline.read_text(encoding="utf-8"))
    edited["fields"] = [field for field in edited["fields"] if field["name"] != "price"]
    current = tmp_path / "current.json"
    current.write_text(json.dumps(edited), encoding="utf-8")

    result = runner.invoke(app, ["diff", str(baseline), str(current)])

    assert result.exit_code == 2
    assert "BREAKING" in result.output and "price: field removed" in result.output
    unchanged = runner.invoke(app, ["diff", str(baseline), str(baseline)])
    assert unchanged.exit_code == 0 and "no structural changes" in unchanged.output


def test_integrate_with_baseline_reports_drift(tmp_path):
    first = runner.invoke(app, ["integrate", str(FIXTURES / "decimal_comma.csv"), "--out", str(tmp_path)])
    assert first.exit_code == 0
    again = runner.invoke(
        app,
        [
            "integrate",
            str(FIXTURES / "decimal_comma.csv"),
            "--out",
            str(tmp_path),
            "--baseline",
            str(tmp_path / "decimal_comma.structure.json"),
            "--strict",
        ],
    )
    assert again.exit_code == 0 and "no structural changes" in again.output
