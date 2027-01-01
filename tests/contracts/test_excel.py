import datetime
import zipfile

import pytest

from opdat_schema import check, integrate
from opdat_schema.connectors import TabularConnector
from opdat_schema.domain.errors import DiscoveryError
from opdat_schema.geo import read_frames

openpyxl = pytest.importorskip("openpyxl")

HEADER = ["Key\n(region)", "Name", "Bike-\ntheft", "Burglary", "Counted on"]


def _workbook(path, header=HEADER):
    """A report-style workbook: title rows, a wrapped header in row 4, a gap, a total and a footnote."""
    workbook = openpyxl.Workbook()
    cover = workbook.active
    cover.title = "Cover"
    cover.append(["Crime atlas"])
    sheet = workbook.create_sheet("Rates 2025")
    sheet.append(["Rates per 100,000 inhabitants"])
    sheet.append([])
    sheet.append([])
    sheet.append(header)
    sheet.append(["011001", "Tiergarten Süd", 1887.6, 252, datetime.date(2026, 4, 30)])
    sheet.append(["011002", "Regierungsviertel", 1861.4, "-", None])
    sheet.append([None, None, None, None, None])
    sheet.append(["999999", "Berlin", 579.9, 272, None])
    sheet.append(["   ", None, None, None, None])
    workbook.save(path)
    return path


def test_sheet_header_row_na_values_and_rename(tmp_path):
    path = _workbook(tmp_path / "atlas.xlsx")
    connector = TabularConnector(
        path,
        sheet="Rates 2025",
        header_row=4,
        na_values=("-",),
        rename={"Key (region)": "key", "Bike- theft": "bike_theft", "Not there": "ignored"},
    )

    assert connector.format == "xlsx" and connector.raw_format == "xlsx"
    assert connector.source.layer == "Rates 2025" and connector.discover().total_count == 3
    sample = connector.fetch_sample()
    assert sample.columns == ("key", "Name", "bike_theft", "Burglary", "Counted on") and not sample.sampled
    assert sample.rows == [
        {"key": "011001", "Name": "Tiergarten Süd", "bike_theft": 1887.6, "Burglary": 252, "Counted on": "2026-04-30"},
        {"key": "011002", "Name": "Regierungsviertel", "bike_theft": 1861.4, "Burglary": None, "Counted on": None},
        {"key": "999999", "Name": "Berlin", "bike_theft": 579.9, "Burglary": 272, "Counted on": None},
    ]
    assert connector.fetch_sample(2).sampled and len(connector.fetch_sample(2)) == 2

    result = check(integrate(connector))
    types = {field.name: field.type for field in result.structure.fields}
    assert types["key"] == "string" and types["bike_theft"] == "number" and types["Burglary"] == "integer"

    downloaded = connector.download(tmp_path / "copy.xlsx")
    assert downloaded.rows == 3
    (frame,) = list(read_frames(connector, tmp_path / "copy.xlsx"))
    assert frame["key"].tolist() == ["011001", "011002", "999999"] and "geometry" not in frame.columns


def test_first_sheet_is_the_default_and_problems_are_named(tmp_path):
    path = _workbook(tmp_path / "atlas.xlsx")
    assert TabularConnector(path).fetch_sample().columns == ("Crime atlas",)
    with pytest.raises(DiscoveryError, match="sheets: Cover, Rates 2025"):
        TabularConnector(path, sheet="Rates 2024").fetch_sample()
    with pytest.raises(DiscoveryError, match="row 2 of the sheet holds no column names"):
        TabularConnector(path, sheet="Rates 2025", header_row=2).fetch_sample()
    duplicated = _workbook(tmp_path / "twice.xlsx", header=["Key", "Name", "Name", "A", "B"])
    with pytest.raises(DiscoveryError, match=r"duplicate column names \['Name'\]"):
        TabularConnector(duplicated, sheet="Rates 2025", header_row=4).fetch_sample()
    with pytest.raises(DiscoveryError, match="duplicate column names"):
        TabularConnector(path, sheet="Rates 2025", header_row=4, rename={"Burglary": "Name"}).fetch_sample()


def test_excel_inside_a_zip_and_option_validation(tmp_path):
    path = _workbook(tmp_path / "atlas.xlsx")
    with zipfile.ZipFile(tmp_path / "bundle.zip", "w") as archive:
        archive.write(path, "reports/atlas.xlsx")
    connector = TabularConnector(tmp_path / "bundle.zip", member="reports/atlas.xlsx", sheet="Rates 2025", header_row=4)
    assert connector.source.layer == "reports/atlas.xlsx#Rates 2025" and len(connector.fetch_sample()) == 3

    csv_path = tmp_path / "rows.csv"
    csv_path.write_text("a,b\n1,2\n", encoding="utf-8")
    with pytest.raises(DiscoveryError, match="sheet only applies"):
        TabularConnector(csv_path, sheet="x")
    with pytest.raises(DiscoveryError, match="header_row"):
        TabularConnector(csv_path, header_row=0)
    with pytest.raises(DiscoveryError, match="same name"):
        TabularConnector(csv_path, rename={"a": "x", "b": "x"})
    with pytest.raises(DiscoveryError, match="GeoJSON"):
        TabularConnector(tmp_path / "x.geojson", rename={"a": "b"})


def test_csv_with_title_lines_na_values_and_rename(tmp_path):
    path = tmp_path / "report.csv"
    path.write_text(
        "Report 2025\nsource: office\nkey;lon;lat;value\nA;13,4;52,5;-\nB;13,5;52,6;1,5\n", encoding="utf-8"
    )
    connector = TabularConnector(
        path, header_row=3, decimal=",", na_values=("-",), point_columns=("lon", "lat"), rename={"value": "rate"}
    )
    sample = connector.fetch_sample()
    assert sample.columns == ("key", "lon", "lat", "rate")
    assert sample.rows == [
        {"key": "A", "lon": 13.4, "lat": 52.5, "rate": None},
        {"key": "B", "lon": 13.5, "lat": 52.6, "rate": 1.5},
    ]
    assert sample.geometries is not None and sample.geometries[1] == {"type": "Point", "coordinates": [13.5, 52.6]}
