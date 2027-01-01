"""OpenStreetMap via the Overpass API, selected and classified by declarative tag rules.

The same ``TagRule`` objects generate the Overpass QL query and classify the
downloaded elements, so the query and the parser cannot drift apart.
"""

import json
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any

from opendata_schema.connectors.http import Http, HttpOptions, Progress, write_meta
from opendata_schema.domain.errors import DiscoveryError
from opendata_schema.domain.source import Discovery, DownloadResult, LayerInfo, RawDataset, SourceRef
from opendata_schema.domain.structure import FieldSpec

logger = logging.getLogger(__name__)
WGS84 = "EPSG:4326"


@dataclass(frozen=True)
class TagRule:
    """A conjunction of tag conditions.

    ``tags`` maps a key to one accepted value or a set of accepted values;
    ``contains`` maps a key to a value that must appear in the tag's
    semicolon-separated list (``cuisine=pizza;coffee_shop``).
    """

    tags: Mapping[str, str | frozenset[str]]
    contains: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        normalised: dict[str, str | frozenset[str]] = {
            key: value if isinstance(value, str) else frozenset(value) for key, value in self.tags.items()
        }
        object.__setattr__(self, "tags", MappingProxyType(normalised))
        object.__setattr__(self, "contains", MappingProxyType(dict(self.contains)))
        if not self.tags and not self.contains:
            raise ValueError("A TagRule needs at least one condition")

    def clause(self) -> str:
        """The rule as Overpass QL filters, e.g. ``["amenity"~"^(bar|pub)$"]``."""
        parts = []
        for key, value in sorted(self.tags.items()):
            if isinstance(value, str):
                parts.append(f'["{key}"="{value}"]')
            else:
                parts.append(f'["{key}"~"^({"|".join(sorted(value))})$"]')
        for key, value in sorted(self.contains.items()):
            parts.append(f'["{key}"~"(^|;){re.escape(value)}(;|$)"]')
        return "".join(parts)

    def matches(self, tags: Mapping[str, str]) -> bool:
        for key, value in self.tags.items():
            accepted = {value} if isinstance(value, str) else value
            if tags.get(key) not in accepted:
                return False
        return all(value in str(tags.get(key, "")).split(";") for key, value in self.contains.items())


class OverpassConnector:
    raw_format = "overpass-json"

    def __init__(
        self,
        url: str,
        area: str,
        categories: Mapping[str, Sequence[TagRule]],
        *,
        keep_tags: Sequence[str] = ("name",),
        timeout_seconds: int = 180,
        http: HttpOptions | None = None,
    ) -> None:
        if not categories:
            raise ValueError("at least one category is required")
        self.url = url
        self.area = area
        self.categories: Mapping[str, tuple[TagRule, ...]] = MappingProxyType(
            {name: tuple(rules) for name, rules in categories.items()}
        )
        self.keep_tags = tuple(keep_tags)
        self.timeout_seconds = timeout_seconds
        self.http_options = http or HttpOptions()
        self._http: Http | None = None

    @property
    def http(self) -> Http:
        if self._http is None:
            self._http = Http(self.http_options)
        return self._http

    @property
    def source(self) -> SourceRef:
        return SourceRef(kind="overpass", endpoint=self.url, query=self.query())

    def query(self, limit: int | None = None) -> str:
        clauses = sorted({f"nwr(area.a){rule.clause()};" for rules in self.categories.values() for rule in rules})
        out = "out center tags;" if limit is None else f"out center tags {int(limit)};"
        return f"[out:json][timeout:{self.timeout_seconds}];{self.area}->.a;({''.join(clauses)});{out}"

    def classify(self, tags: Mapping[str, str]) -> list[str]:
        return [name for name, rules in self.categories.items() if any(rule.matches(tags) for rule in rules)]

    # --------------------------------------------------------------- discovery

    def discover(self) -> Discovery:
        layers = tuple(
            LayerInfo(name=name, title=" OR ".join(rule.clause() for rule in rules), crs=WGS84)
            for name, rules in self.categories.items()
        )
        return Discovery(
            source=self.source,
            title="Overpass API",
            layers=layers,
            crs=WGS84,
            output_formats=("application/json",),
            supports_paging=False,
            notes=("Overpass has no schema endpoint; the structure is inferred from a sample",),
        )

    def declared(self) -> list[FieldSpec] | None:
        fields = [
            FieldSpec(
                name="osm_type",
                type="string",
                nullable=False,
                required=True,
                role="category",
                enum=("node", "relation", "way"),
            ),
            FieldSpec(
                name="osm_id",
                type="integer",
                nullable=False,
                required=True,
                role="identifier",
                description="OSM element id; unique together with category (an element may match several categories)",
            ),
            FieldSpec(
                name="category",
                type="string",
                nullable=False,
                required=True,
                role="category",
                enum=tuple(sorted(self.categories)),
            ),
            FieldSpec(
                name="lat",
                type="number",
                nullable=False,
                required=True,
                role="measure",
                description="WGS84 latitude of the node or centre",
            ),
            FieldSpec(
                name="lon",
                type="number",
                nullable=False,
                required=True,
                role="measure",
                description="WGS84 longitude of the node or centre",
            ),
        ]
        fields.extend(
            FieldSpec(name=tag, type="string", nullable=True, required=False, role="text", description=f"OSM tag {tag}")
            for tag in self.keep_tags
        )
        return fields

    # ----------------------------------------------------------------- parsing

    @staticmethod
    def _elements(payload: Any) -> list[dict[str, Any]]:
        elements = payload.get("elements") if isinstance(payload, dict) else None
        if not isinstance(elements, list):
            raise DiscoveryError("Overpass response must contain an 'elements' list")
        return elements

    def rows_from_elements(self, elements: Sequence[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], list[Any]]:
        rows: list[dict[str, Any]] = []
        geometries: list[Any] = []
        for element in elements:
            tags = element.get("tags") or {}
            categories = self.classify(tags)
            if not categories:
                continue
            location = element if element.get("type") == "node" else element.get("center") or {}
            if "lat" not in location or "lon" not in location:
                continue
            for category in categories:
                row: dict[str, Any] = {
                    "osm_type": element.get("type"),
                    "osm_id": int(element["id"]),
                    "category": category,
                    "lat": float(location["lat"]),
                    "lon": float(location["lon"]),
                }
                row.update({tag: tags.get(tag) for tag in self.keep_tags})
                rows.append(row)
                geometries.append({"type": "Point", "coordinates": [float(location["lon"]), float(location["lat"])]})
        return rows, geometries

    def _dataset(self, elements: Sequence[Mapping[str, Any]], sampled: bool) -> RawDataset:
        rows, geometries = self.rows_from_elements(elements)
        return RawDataset(
            source=self.source,
            rows=rows,
            sampled=sampled,
            total_count=None if sampled else len(rows),
            geometry_column="geometry",
            crs=WGS84,
            geometries=geometries,
            columns=("osm_type", "osm_id", "category", "lat", "lon", *self.keep_tags),
        )

    def fetch_sample(self, limit: int = 500) -> RawDataset:
        payload = self.http.post_json(self.url, data={"data": self.query(limit)})
        return self._dataset(self._elements(payload), sampled=True)

    def read_file(self, path: Path) -> RawDataset:
        with path.open("rb") as handle:
            return self._dataset(self._elements(json.load(handle)), sampled=False)

    # ---------------------------------------------------------------- download

    def raw_paths(self, path: Path) -> list[Path]:
        return [path] if path.is_file() else []

    def download(self, path: Path, progress: Progress | None = None) -> DownloadResult:
        size = self.http.download("POST", self.url, path, data={"data": self.query()}, progress=progress).bytes
        with path.open("rb") as handle:
            count = len(self._elements(json.load(handle)))
        meta = write_meta(
            path,
            {
                "source": self.source.model_dump(mode="json"),
                "crs": WGS84,
                "rows": count,
                "bytes": size,
                "files": [path.name],
            },
        )
        logger.info("Downloaded %d OpenStreetMap elements into %s", count, path)
        return DownloadResult(paths=(str(path),), meta_path=str(meta), rows=count, bytes=size, crs=WGS84)
