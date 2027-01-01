"""Command line: ``opdat_schema discover | integrate | diff``. Requires the ``[cli]`` extra."""

from collections.abc import Sequence
from pathlib import Path
from typing import Annotated

import typer

from opdat_schema import pipeline
from opdat_schema.connectors import (
    GtfsDeparturesConnector,
    HttpOptions,
    OverpassConnector,
    RasterConnector,
    TabularConnector,
    TagRule,
    WfsConnector,
)
from opdat_schema.domain.errors import AdapterError
from opdat_schema.domain.ports import SourceConnector
from opdat_schema.domain.structure import InferredStructure
from opdat_schema.emitters import EMITTERS, EXTENSIONS

app = typer.Typer(help="Discover, profile, structure and drift-check open (geo)data sources.", no_args_is_help=True)

Location = Annotated[str, typer.Argument(help="WFS endpoint, Overpass endpoint, file path or file URL")]
LayerOption = Annotated[str | None, typer.Option("--layer", "-l", help="WFS feature type (namespace:name)")]
KindOption = Annotated[
    str | None, typer.Option("--kind", help="wfs | overpass | tabular | gtfs | raster (inferred when omitted)")
]
CategoryOption = Annotated[
    list[str] | None,
    typer.Option("--category", "-c", help="Overpass category as name=key:value[,key:value]; repeat for more"),
]
AreaOption = Annotated[str | None, typer.Option("--area", help='Overpass area clause, e.g. area["name"="Berlin"]')]
TimeoutOption = Annotated[float, typer.Option("--timeout", help="HTTP timeout in seconds")]
UserAgentOption = Annotated[str | None, typer.Option("--user-agent", help="User-Agent header")]
MemberOption = Annotated[str | None, typer.Option("--member", help="file inside a zip archive, e.g. csv/rows.csv")]
DecimalOption = Annotated[str | None, typer.Option("--decimal", help="decimal mark of a CSV file, e.g. ','")]
PointColumnsOption = Annotated[
    str | None, typer.Option("--point-columns", help="x,y (lon,lat) columns to turn into point geometries")
]
CrsOption = Annotated[
    str | None, typer.Option("--crs", help="CRS of --point-columns (default OGC:CRS84), or of a raster that names none")
]
SheetOption = Annotated[str | None, typer.Option("--sheet", help="worksheet of an Excel file (default: the first)")]
HeaderRowOption = Annotated[int, typer.Option("--header-row", help="1-based row holding the column names")]
NaOption = Annotated[list[str] | None, typer.Option("--na", help="cell text that means no value; repeat for more")]
WindowOption = Annotated[str, typer.Option("--window", help="GTFS departure window as HH:MM-HH:MM")]
WeekdayOption = Annotated[str, typer.Option("--weekday", help="GTFS service day: the busiest date of this weekday")]


def build_connector(
    location: str,
    layer: str | None,
    kind: str | None,
    categories: Sequence[str] | None,
    area: str | None,
    timeout: float,
    user_agent: str | None,
    member: str | None = None,
    decimal: str | None = None,
    point_columns: str | None = None,
    crs: str | None = None,
    sheet: str | None = None,
    header_row: int = 1,
    na: Sequence[str] | None = None,
    window: str = "07:00-09:00",
    weekday: str = "tuesday",
) -> SourceConnector:
    http = HttpOptions(timeout=timeout, user_agent=user_agent) if user_agent else HttpOptions(timeout=timeout)
    resolved = kind or (
        "overpass"
        if "overpass" in location.lower()
        else "raster"
        if location.split("?")[0].lower().endswith((".tif", ".tiff"))
        else "tabular"
        if _looks_tabular(location, member)
        else "wfs"
    )
    if resolved == "wfs":
        return WfsConnector(location, layer, http=http)
    if resolved == "gtfs":
        start, _, end = window.partition("-")
        return GtfsDeparturesConnector(location, window=(start.strip(), end.strip()), weekday=weekday, http=http)
    if resolved == "raster":
        return RasterConnector(location, crs=crs, http=http)
    if resolved == "tabular":
        columns: tuple[str, str] | None = None
        if point_columns:
            parts = tuple(part.strip() for part in point_columns.split(","))
            if len(parts) != 2:
                raise typer.BadParameter("--point-columns must be two column names: x,y")
            columns = (parts[0], parts[1])
        return TabularConnector(
            location,
            member=member,
            decimal=decimal,
            point_columns=columns,
            crs=crs,
            sheet=sheet,
            header_row=header_row,
            na_values=tuple(na or ()),
            http=http,
        )
    if resolved == "overpass":
        if not categories or not area:
            raise typer.BadParameter("Overpass needs --area and at least one --category name=key:value")
        rules: dict[str, list[TagRule]] = {}
        for item in categories:
            name, _, spec = item.partition("=")
            if not spec:
                raise typer.BadParameter(f"--category {item!r} must look like name=key:value[,key:value]")
            tags = {}
            for pair in spec.split(","):
                key, _, value = pair.partition(":")
                if not value:
                    raise typer.BadParameter(f"--category {item!r}: condition {pair!r} must be key:value")
                tags[key] = value
            rules.setdefault(name, []).append(TagRule(tags))
        return OverpassConnector(location, area, rules, http=http)
    raise typer.BadParameter(f"unknown kind {resolved!r}")


def _looks_tabular(location: str, member: str | None = None) -> bool:
    lowered = location.split("?")[0].lower()
    return (
        member is not None
        or Path(location).is_file()
        or lowered.endswith((".csv", ".tsv", ".txt", ".json", ".geojson", ".parquet", ".zip", ".xlsx", ".xlsm"))
    )


def _timing_table(result: pipeline.IntegrationResult) -> str:
    lines = [f"{'stage':<10}{'seconds':>9}{'rows':>12}  note"]
    for stage in result.report.stages:
        rows = "" if stage.rows is None else f"{stage.rows:,}"
        lines.append(f"{stage.stage:<10}{stage.seconds:>9.3f}{rows:>12}  {stage.note or ''}")
    lines.append(f"{'total':<10}{result.report.total_seconds:>9.3f}")
    return "\n".join(lines)


def _structure_summary(structure: InferredStructure) -> str:
    projection = {True: "projected", False: "geographic", None: "unknown"}[structure.is_projected]
    lines = [
        f"{len(structure.fields)} fields; geometry {structure.geometry_family}; CRS {structure.crs or 'unknown'}"
        f" ({projection}); ~{structure.row_count_estimate or '?'} rows;"
        f" keys: {', '.join(structure.primary_key_candidates) or '-'}"
    ]
    for field in structure.fields:
        flags = "required" if field.required else "nullable" if field.nullable else "present"
        description = f"  {field.description}" if field.description else ""
        lines.append(f"  {field.name:<24}{field.type:<9}{field.role:<11}{flags:<9}{description}")
    for note in structure.notes:
        lines.append(f"  note: {note}")
    return "\n".join(lines)


@app.command()
def discover(
    location: Location,
    layer: LayerOption = None,
    kind: KindOption = None,
    category: CategoryOption = None,
    area: AreaOption = None,
    timeout: TimeoutOption = 60.0,
    user_agent: UserAgentOption = None,
    member: MemberOption = None,
    decimal: DecimalOption = None,
    point_columns: PointColumnsOption = None,
    crs: CrsOption = None,
    sheet: SheetOption = None,
    header_row: HeaderRowOption = 1,
    na: NaOption = None,
    window: WindowOption = "07:00-09:00",
    weekday: WeekdayOption = "tuesday",
) -> None:
    """List what a source offers: layers, CRS, formats, feature count and declared fields."""
    connector = build_connector(
        location,
        layer,
        kind,
        category,
        area,
        timeout,
        user_agent,
        member,
        decimal,
        point_columns,
        crs,
        sheet,
        header_row,
        na,
        window,
        weekday,
    )
    try:
        discovery = connector.discover()
        typer.echo(f"{discovery.title or discovery.source.endpoint}")
        for info in discovery.layers:
            marker = "*" if info.name == layer else " "
            typer.echo(f" {marker} {info.name:<50} {info.crs or '':<12} {info.title or ''}")
        if discovery.total_count is not None:
            typer.echo(f"features: {discovery.total_count:,}")
        if discovery.output_formats:
            typer.echo(f"formats: {', '.join(discovery.output_formats)}")
        for note in discovery.notes:
            typer.echo(f"note: {note}")
        declared = connector.declared() if layer or kind != "wfs" else None
        if declared:
            typer.echo("declared fields:")
            for field in declared:
                typer.echo(f"  {field.name:<24}{field.declared_type or field.type:<28}{field.description or ''}")
    except AdapterError as error:
        typer.echo(f"error: {error}", err=True)
        raise typer.Exit(code=1) from error


@app.command()
def integrate(
    location: Location,
    layer: LayerOption = None,
    kind: KindOption = None,
    category: CategoryOption = None,
    area: AreaOption = None,
    baseline: Annotated[Path | None, typer.Option("--baseline", "-b", help="structure JSON to diff against")] = None,
    emit: Annotated[
        list[str] | None, typer.Option("--emit", "-e", help=f"one of {', '.join(EMITTERS)}; repeat")
    ] = None,
    out: Annotated[Path, typer.Option("--out", "-o", help="directory for emitted files")] = Path("."),
    sample: Annotated[int, typer.Option("--sample", help="rows to sample")] = 500,
    strict: Annotated[bool, typer.Option("--strict", help="exit 2 on breaking drift")] = False,
    timeout: TimeoutOption = 60.0,
    user_agent: UserAgentOption = None,
    member: MemberOption = None,
    decimal: DecimalOption = None,
    point_columns: PointColumnsOption = None,
    crs: CrsOption = None,
    sheet: SheetOption = None,
    header_row: HeaderRowOption = 1,
    na: NaOption = None,
    window: WindowOption = "07:00-09:00",
    weekday: WeekdayOption = "tuesday",
) -> None:
    """Discover, sample, profile and structure a source; write the structure and optional schemas."""
    connector = build_connector(
        location,
        layer,
        kind,
        category,
        area,
        timeout,
        user_agent,
        member,
        decimal,
        point_columns,
        crs,
        sheet,
        header_row,
        na,
        window,
        weekday,
    )
    try:
        result = pipeline.integrate(connector, baseline, sample_limit=sample)
    except AdapterError as error:
        typer.echo(f"error: {error}", err=True)
        raise typer.Exit(code=1) from error
    typer.echo(_timing_table(result))
    typer.echo(_structure_summary(result.structure))
    out.mkdir(parents=True, exist_ok=True)
    stem = (layer or sheet or Path(member or location.split("?")[0]).stem or "source").replace(":", "_")
    structure_path = pipeline.save_structure(result.structure, out / f"{stem}.structure.json")
    typer.echo(f"wrote {structure_path}")
    for name in emit or []:
        emitter = EMITTERS.get(name)
        if emitter is None:
            typer.echo(f"unknown emitter {name!r}; choose from {', '.join(EMITTERS)}", err=True)
            raise typer.Exit(code=1)
        target = out / f"{stem}.{name}.{EXTENSIONS.get(name, 'txt')}"
        target.write_text(emitter.emit(result.structure), encoding="utf-8")
        typer.echo(f"wrote {target}")
    if result.diff is not None:
        typer.echo(pipeline.format_diff(result.diff))
        if strict and result.diff.breaking:
            raise typer.Exit(code=2)


@app.command()
def diff(
    baseline: Annotated[Path, typer.Argument(help="baseline structure JSON")],
    current: Annotated[Path, typer.Argument(help="current structure JSON")],
) -> None:
    """Classify the differences between two structure files; exit 2 when breaking."""
    from opdat_schema.core import drift

    schema_diff = drift.diff(pipeline.load_structure(baseline), pipeline.load_structure(current))
    typer.echo(pipeline.format_diff(schema_diff))
    if schema_diff.breaking:
        raise typer.Exit(code=2)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
