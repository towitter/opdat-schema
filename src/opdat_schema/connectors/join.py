"""Attach the columns of a table to the features of a geodata source through a shared key.

Statistics are often published as a spreadsheet keyed by an area code while the
areas themselves live in a WFS layer. ``JoinedConnector`` presents the two as one
source: it samples, downloads and reads both and matches the rows by key, so the
combination profiles, drift-checks and loads like any single geodata source.
"""

from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from opdat_schema.connectors.http import Progress
from opdat_schema.connectors.tabular import TabularConnector
from opdat_schema.domain.errors import DiscoveryError
from opdat_schema.domain.ports import SourceConnector
from opdat_schema.domain.source import Discovery, DownloadResult, RawDataset, SourceRef
from opdat_schema.domain.structure import FieldSpec

How = Literal["left", "inner"]
TABLE_ROW_LIMIT = 1_000_000  # the table is held in memory; larger ones are refused instead of cut


class JoinedConnector:
    """The features of ``geometries`` with the columns of ``table`` added where the keys match.

    ``on`` names the key column of the geometry source and the key column of the
    table (after the table's own ``rename``). Keys are compared as stripped text,
    so ``011001`` matches whether it is stored as text on one side or not, but a
    number that lost its leading zero does not. With ``how="left"`` (default) every
    feature is kept and features without a table row get nulls; ``"inner"`` drops
    them. Table rows without a feature (totals, "not assignable") are always
    dropped. A key that occurs twice in the table, or a table column that already
    exists on the features, is an error.
    """

    raw_format = "joined"

    def __init__(
        self, geometries: SourceConnector, table: TabularConnector, *, on: tuple[str, str], how: How = "left"
    ) -> None:
        if len(on) != 2 or not all(on):
            raise DiscoveryError("on must name the key column of the geometries and of the table")
        if how not in ("left", "inner"):
            raise DiscoveryError(f"how must be 'left' or 'inner', not {how!r}")
        self.geometries = geometries
        self.table = table
        self.on = (str(on[0]), str(on[1]))
        self.how: How = how

    @property
    def source(self) -> SourceRef:
        left, right = self.geometries.source, self.table.source
        table = right.endpoint if right.layer is None else f"{right.endpoint}#{right.layer}"
        return SourceRef(
            kind="join",
            endpoint=left.endpoint,
            layer=left.layer,
            query=f"{self.how} join on {self.on[0]} = {self.on[1]} of {table}",
            version=left.version,
        )

    def discover(self) -> Discovery:
        discovery = self.geometries.discover()
        note = f"joined with {self.table.source.endpoint} on {self.on[0]} = {self.on[1]}"
        return discovery.model_copy(update={"source": self.source, "notes": (*discovery.notes, note)})

    def declared(self) -> list[FieldSpec] | None:
        """The declared fields of the geometry source; the table's columns are inferred from the sample."""
        return self.geometries.declared()

    def table_path(self, path: Path) -> Path:
        """Where ``download(path)`` stores the table, next to the geometry file."""
        suffix = Path(self.table.location.split("?")[0]).suffix or f".{self.table.raw_format}"
        return path.with_name(f"{path.stem}.table{suffix}")

    # ------------------------------------------------------------------- joining

    def lookup(self, table: RawDataset) -> dict[str, dict[str, Any]]:
        """The table rows by key; raises on a missing key column or a repeated key."""
        key = self.on[1]
        if key not in table.columns:
            raise DiscoveryError(f"the table has no key column {key!r}; columns: {', '.join(table.columns)}")
        if table.sampled:
            raise DiscoveryError(f"the table has more than {TABLE_ROW_LIMIT:,} rows; too large to join in memory")
        rows: dict[str, dict[str, Any]] = {}
        for row in table.rows:
            value = row.get(key)
            if value is None or not str(value).strip():
                continue
            text = str(value).strip()
            if text in rows:
                raise DiscoveryError(f"the table key {key!r} is not unique: {text!r} occurs more than once")
            rows[text] = row
        return rows

    def added_columns(self, table: RawDataset, existing: tuple[str, ...] | list[str]) -> tuple[str, ...]:
        """The table columns the join adds (all but its key); raises when one collides with a feature column."""
        added = tuple(name for name in table.columns if name != self.on[1])
        clashes = sorted(set(added) & set(existing))
        if clashes:
            raise DiscoveryError(f"table columns {clashes} already exist on the features; rename them in the table")
        return added

    def join(self, features: RawDataset, table: RawDataset) -> RawDataset:
        if self.on[0] not in features.columns:
            raise DiscoveryError(
                f"the features have no key column {self.on[0]!r}; columns: {', '.join(features.columns)}"
            )
        lookup = self.lookup(table)
        added = self.added_columns(table, features.columns)
        rows: list[dict[str, Any]] = []
        kept: list[int] = []
        for index, row in enumerate(features.rows):
            match: Mapping[str, Any] | None = lookup.get(str(row.get(self.on[0])).strip())
            if match is None and self.how == "inner":
                continue
            rows.append({**row, **{name: None if match is None else match.get(name) for name in added}})
            kept.append(index)
        geometries = None if features.geometries is None else [features.geometries[index] for index in kept]
        dropped = len(features.rows) - len(rows)
        return RawDataset(
            source=self.source,
            rows=rows,
            sampled=features.sampled,
            total_count=None if dropped or features.total_count is None else features.total_count,
            geometry_column=features.geometry_column,
            crs=features.crs,
            geometries=geometries,
            columns=(*features.columns, *added),
        )

    # ------------------------------------------------------------------------ I/O

    def fetch_sample(self, limit: int = 500) -> RawDataset:
        return self.join(self.geometries.fetch_sample(limit), self.table.fetch_sample(TABLE_ROW_LIMIT))

    def read_table(self, path: Path) -> RawDataset:
        """The downloaded table belonging to the geometry file at ``path``."""
        return self.table.read_file(self.table_path(path))

    def raw_paths(self, path: Path) -> list[Path]:
        table = self.table.raw_paths(self.table_path(path))
        features = self.geometries.raw_paths(path)
        return [*features, *table] if features and table else []

    def download(self, path: Path, progress: Progress | None = None) -> DownloadResult:
        if progress is None:
            features = self.geometries.download(path)
        else:
            features = self.geometries.download(path, progress=progress)  # type: ignore[call-arg]
        table = self.table.download(self.table_path(path))
        self.lookup(self.read_table(path))  # fail now, not at read time, when the key is missing or repeated
        return DownloadResult(
            paths=(*features.paths, *table.paths),
            meta_path=features.meta_path,
            rows=features.rows,
            bytes=features.bytes + table.bytes,
            crs=features.crs,
            pages=features.pages,
            notes=features.notes,
            unchanged=features.unchanged and table.unchanged,
        )
