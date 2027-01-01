"""OGC Web Feature Service connector (WFS 2.0.0, with 1.1.0 request names as fallback).

Discovery reads GetCapabilities and probes the feature count; ``declared()`` parses
the DescribeFeatureType XSD including ``xsd:documentation``; samples and full
downloads use GetFeature as GeoJSON. Full downloads follow the server's ``next``
links when it provides them, fall back to ``count``/``startIndex`` paging, and
refuse to pretend a truncated response is complete.
"""

import difflib
import json
import logging
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

from opendata_schema.connectors.http import Http, HttpOptions, Progress, meta_path, read_meta, write_meta
from opendata_schema.core.analyzer import looks_like_identifier, value_type_from_xsd
from opendata_schema.core.crs import normalise_crs
from opendata_schema.domain.errors import DiscoveryError, TruncatedResponseError
from opendata_schema.domain.source import Discovery, DownloadResult, LayerInfo, RawDataset, SourceRef
from opendata_schema.domain.structure import FieldSpec

logger = logging.getLogger(__name__)
ENVELOPE_WINDOW = 64 * 1024
_NUMBER_MATCHED = re.compile(r'"numberMatched"\s*:\s*("unknown"|\d+)')
_TOTAL_FEATURES = re.compile(r'"totalFeatures"\s*:\s*("unknown"|\d+)')
_NUMBER_RETURNED = re.compile(r'"numberReturned"\s*:\s*(\d+)')
_LINK_OBJECT = re.compile(r"\{[^{}]*\"rel\"\s*:\s*\"next\"[^{}]*\}")
_CRS_OBJECT = re.compile(r'"crs"\s*:\s*(\{[^{}]*\{[^{}]*\}\s*\})')


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _children(element: ET.Element, name: str) -> list[ET.Element]:
    return [child for child in element if _local(child.tag) == name]


def _find(element: ET.Element, name: str) -> ET.Element | None:
    for node in element.iter():
        if _local(node.tag) == name:
            return node
    return None


def _text(element: ET.Element | None) -> str | None:
    if element is None or element.text is None:
        return None
    value = element.text.strip()
    return value or None


@dataclass(frozen=True)
class Envelope:
    """The non-feature parts of a GetFeature JSON response."""

    number_matched: int | None
    number_returned: int | None
    next_url: str | None
    crs: str | None
    matched_unknown: bool = False


def parse_envelope(text: str) -> Envelope:
    matched = _NUMBER_MATCHED.search(text) or _TOTAL_FEATURES.search(text)
    returned = _NUMBER_RETURNED.search(text)
    next_url = None
    for candidate in _LINK_OBJECT.finditer(text):
        try:
            link = json.loads(candidate.group(0))
        except json.JSONDecodeError:
            continue
        if link.get("rel") == "next" and link.get("href"):
            next_url = str(link["href"])
            break
    crs = None
    crs_match = _CRS_OBJECT.search(text)
    if crs_match:
        try:
            crs = normalise_crs(str(json.loads(crs_match.group(1)).get("properties", {}).get("name")))
        except (json.JSONDecodeError, AttributeError):
            crs = None
    unknown = matched is not None and matched.group(1) == '"unknown"'
    return Envelope(
        number_matched=None if matched is None or unknown else int(matched.group(1)),
        number_returned=None if returned is None else int(returned.group(1)),
        next_url=next_url,
        crs=crs,
        matched_unknown=unknown,
    )


def read_envelope(path: Path) -> Envelope:
    """Parse counts and links from the head and tail of a (possibly huge) GeoJSON file."""
    size = path.stat().st_size
    with path.open("rb") as handle:
        head = handle.read(ENVELOPE_WINDOW)
        if size > ENVELOPE_WINDOW:
            handle.seek(max(0, size - ENVELOPE_WINDOW))
            tail = handle.read()
        else:
            tail = b""
    return parse_envelope((tail + b"\n" + head).decode("utf-8", errors="replace"))


def _count_features(path: Path) -> int:
    try:
        import pyogrio

        count = int(pyogrio.read_info(path)["features"])
        if count >= 0:
            return count
    except ImportError:
        pass
    with path.open("rb") as handle:
        return len(json.load(handle).get("features", []))


class WfsConnector:
    raw_format = "geojson"

    def __init__(
        self,
        url: str,
        type_name: str | None = None,
        *,
        version: str = "2.0.0",
        page_size: int | None = None,
        http: HttpOptions | None = None,
    ) -> None:
        self.url = url
        self.type_name = type_name
        self.version = version
        self.page_size = page_size
        self.http_options = http or HttpOptions()
        self._http: Http | None = None
        self._discovery: Discovery | None = None
        self._declared: list[FieldSpec] | None = None

    # ------------------------------------------------------------------ basics

    @property
    def source(self) -> SourceRef:
        return SourceRef(kind="wfs", endpoint=self.url, layer=self.type_name, version=self.version)

    @property
    def http(self) -> Http:
        if self._http is None:
            self._http = Http(self.http_options)
        return self._http

    @property
    def _v2(self) -> bool:
        return self.version.startswith("2")

    def _base(self, request: str) -> dict[str, str]:
        return {"service": "WFS", "version": self.version, "request": request}

    def _feature_params(self, count: int | None = None, start_index: int | None = None) -> dict[str, str]:
        if self.type_name is None:
            raise DiscoveryError("type_name is required to request features")
        params = self._base("GetFeature")
        params["typeNames" if self._v2 else "typeName"] = self.type_name
        params["outputFormat"] = "application/json"
        if count is not None:
            params["count" if self._v2 else "maxFeatures"] = str(count)
        if start_index is not None:
            params["startIndex"] = str(start_index)
        return params

    # --------------------------------------------------------------- discovery

    def discover(self) -> Discovery:
        if self._discovery is not None:
            return self._discovery
        root = self._xml(self._base("GetCapabilities"))
        identification = _find(root, "ServiceIdentification")
        title = _text(_find(identification, "Title")) if identification is not None else None
        layers = []
        for feature_type in (node for node in root.iter() if _local(node.tag) == "FeatureType"):
            name = _text(_find(feature_type, "Name"))
            if name is None:
                continue
            crs_node = _find(feature_type, "DefaultCRS")
            if crs_node is None:  # WFS 1.1.0 spelling; never use `or`, childless elements are falsy
                crs_node = _find(feature_type, "DefaultSRS")
            layers.append(
                LayerInfo(name=name, title=_text(_find(feature_type, "Title")), crs=normalise_crs(_text(crs_node)))
            )
        output_formats = self._output_formats(root)
        supports_paging, count_default = self._constraints(root)
        notes: list[str] = []
        if supports_paging is not True:
            notes.append("server does not advertise result paging; downloads follow next links or page by startIndex")
        if count_default is not None:
            notes.append(f"server caps unpaged responses at CountDefault={count_default:,} features")
        total_count: int | None = None
        crs: str | None = None
        if self.type_name is not None:
            names = [layer.name for layer in layers]
            if self.type_name not in names:
                similar = difflib.get_close_matches(self.type_name, names, n=3, cutoff=0.4)
                hint = f"; similar: {', '.join(similar)}" if similar else ""
                raise DiscoveryError(f"layer {self.type_name!r} not offered by {self.url}{hint}")
            crs = next(layer.crs for layer in layers if layer.name == self.type_name)
            total_count, probe_note = self._probe_count()
            if probe_note:
                notes.append(probe_note)
        self._discovery = Discovery(
            source=self.source,
            title=title,
            layers=tuple(layers),
            total_count=total_count,
            crs=crs,
            output_formats=output_formats,
            supports_paging=supports_paging,
            count_default=count_default,
            notes=tuple(notes),
        )
        return self._discovery

    def _xml(self, params: Mapping[str, str]) -> ET.Element:
        text = self.http.get_text(self.url, params=params)
        try:
            root = ET.fromstring(text)
        except ET.ParseError as error:
            raise DiscoveryError(f"{self.url}: response is not XML ({error})") from error
        if _local(root.tag) == "ExceptionReport":
            raise DiscoveryError(f"{self.url}: {_text(_find(root, 'ExceptionText')) or 'service exception'}")
        return root

    @staticmethod
    def _output_formats(root: ET.Element) -> tuple[str, ...]:
        for operation in (node for node in root.iter() if _local(node.tag) == "Operation"):
            if operation.get("name") != "GetFeature":
                continue
            for parameter in (node for node in operation.iter() if _local(node.tag) == "Parameter"):
                if parameter.get("name", "").lower() == "outputformat":
                    values = [
                        value for value in (_text(v) for v in parameter.iter() if _local(v.tag) == "Value") if value
                    ]
                    return tuple(values)
        return ()

    @staticmethod
    def _constraints(root: ET.Element) -> tuple[bool | None, int | None]:
        paging: bool | None = None
        count_default: int | None = None
        for constraint in (node for node in root.iter() if _local(node.tag) == "Constraint"):
            name = constraint.get("name", "")
            default = _text(_find(constraint, "DefaultValue"))
            if name == "ImplementsResultPaging" and default is not None:
                paging = default.upper() == "TRUE"
            elif name == "CountDefault" and default is not None and default.isdigit():
                count_default = int(default)
        return paging, count_default

    def _probe_count(self) -> tuple[int | None, str | None]:
        try:
            text = self.http.get_text(self.url, params=self._feature_params(count=1))
        except Exception as error:  # the probe is best effort
            return None, f"feature count probe failed: {error}"
        envelope = parse_envelope(text[:ENVELOPE_WINDOW] + text[-ENVELOPE_WINDOW:])
        if envelope.number_matched is not None:
            return envelope.number_matched, None
        params = self._feature_params()
        params["resultType"] = "hits"
        params.pop("outputFormat", None)
        try:
            root = self._xml(params)
        except DiscoveryError as error:
            return None, f"feature count unknown ({error})"
        matched = root.get("numberMatched") or root.get("numberOfFeatures")
        if matched and matched.isdigit():
            return int(matched), None
        return None, "feature count unknown"

    # ---------------------------------------------------------------- declared

    def declared(self) -> list[FieldSpec] | None:
        if self._declared is not None:
            return self._declared
        if self.type_name is None:
            return None
        params = self._base("DescribeFeatureType")
        params["typeNames" if self._v2 else "typeName"] = self.type_name
        root = self._xml(params)
        fields = list(self._parse_xsd(root))
        if not fields:
            raise DiscoveryError(f"DescribeFeatureType for {self.type_name} contained no elements")
        self._declared = fields
        return fields

    @staticmethod
    def _parse_xsd(root: ET.Element) -> Iterator[FieldSpec]:
        # Only property elements inside complexType/sequence are fields; the top-level
        # element that names the feature type itself is not.
        sequences = [node for node in root.iter() if _local(node.tag) == "sequence"]
        elements = [node for sequence in sequences for node in sequence.iter() if _local(node.tag) == "element"]
        for element in elements:
            name = element.get("name")
            xsd_type = element.get("type")
            if name is None:
                continue
            if xsd_type is None:
                restriction = _find(element, "restriction")
                xsd_type = restriction.get("base") if restriction is not None else None
            if xsd_type is None:
                continue
            documentation = _text(_find(element, "documentation"))
            nillable = element.get("nillable", "false").lower() == "true"
            optional = element.get("minOccurs", "1") == "0"
            local = xsd_type.split(":")[-1]
            if (
                local.endswith("PropertyType")
                or "Geometry" in local
                or "Point" in local
                or "Surface" in local
                or "Curve" in local
            ):
                yield FieldSpec(
                    name=name,
                    type="json",
                    nullable=nillable or optional,
                    required=not (nillable or optional),
                    role="geometry",
                    declared_type=xsd_type,
                    description=documentation,
                )
                continue
            value_type = value_type_from_xsd(xsd_type) or "string"
            yield FieldSpec(
                name=name,
                type=value_type,
                nullable=nillable or optional,
                required=not (nillable or optional),
                role="text",  # refined by the analyzer
                declared_type=xsd_type,
                description=documentation,
            )

    # ------------------------------------------------------------------ sample

    def fetch_sample(self, limit: int = 500) -> RawDataset:
        discovery = self.discover()
        payload = self.http.get_json(self.url, params=self._feature_params(count=limit))
        features = payload.get("features") if isinstance(payload, dict) else None
        if not isinstance(features, list):
            raise DiscoveryError(f"{self.url}: GetFeature did not return a GeoJSON FeatureCollection")
        rows = [dict(feature.get("properties") or {}) for feature in features]
        geometries = [feature.get("geometry") for feature in features]
        crs_name = (payload.get("crs") or {}).get("properties", {}).get("name") if isinstance(payload, dict) else None
        matched = payload.get("numberMatched") if isinstance(payload, dict) else None
        total = int(matched) if isinstance(matched, int) else discovery.total_count
        geometry_column = next((f.name for f in (self.declared() or []) if f.role == "geometry"), None)
        return RawDataset(
            source=self.source,
            rows=rows,
            sampled=total is None or total > len(rows),
            total_count=total,
            geometry_column=geometry_column
            or str((features[0].get("geometry_name") if features else None) or "geometry"),
            crs=normalise_crs(crs_name) or discovery.crs,
            geometries=geometries,
        )

    # ---------------------------------------------------------------- download

    @staticmethod
    def page_path(path: Path, page: int) -> Path:
        return path if page == 0 else path.with_name(f"{path.stem}.part{page:03d}{path.suffix}")

    def raw_paths(self, path: Path) -> list[Path]:
        later = sorted(path.parent.glob(f"{path.stem}.part*{path.suffix}"))
        return ([path] if path.is_file() else []) + later

    def download(self, path: Path, progress: Progress | None = None) -> DownloadResult:
        discovery = self.discover()
        sort_by = next(
            (f.name for f in (self.declared() or []) if looks_like_identifier(f.name) and f.role != "geometry"), None
        )
        params = self._feature_params(count=self.page_size, start_index=0 if self.page_size else None)
        if self.page_size and sort_by:
            params["sortBy"] = sort_by
        total_rows = 0
        total_bytes = 0
        page = 0
        number_matched: int | None = None
        next_url: str | None = None
        crs: str | None = None
        notes: list[str] = []
        while True:
            target = self.page_path(path, page)
            if next_url:
                total_bytes += self.http.download("GET", next_url, target, progress=progress, conditional=False).bytes
            else:
                downloaded = self.http.download(
                    "GET", self.url, target, params=params, progress=progress, conditional=page == 0
                )
                if downloaded.unchanged:
                    return self._unchanged(path)
                if page == 0:
                    for stale in self.raw_paths(path)[1:]:
                        stale.unlink()
                total_bytes += downloaded.bytes
            envelope = read_envelope(target)
            returned = envelope.number_returned if envelope.number_returned is not None else _count_features(target)
            if crs is None:
                crs = envelope.crs or discovery.crs
            if number_matched is None and envelope.number_matched is not None:
                number_matched = envelope.number_matched
            if returned == 0 and page > 0:
                target.unlink()
                break
            total_rows += returned
            page += 1
            if number_matched is not None and total_rows >= number_matched:
                break
            if envelope.next_url:
                next_url = envelope.next_url
                continue
            if self.page_size and returned >= self.page_size:
                next_url = None
                params["startIndex"] = str(total_rows)
                continue
            if number_matched is not None and total_rows < number_matched:
                raise TruncatedResponseError(
                    f"{self.type_name}: received {total_rows} of {number_matched} features and the server "
                    "offers no further page; set page_size to page explicitly"
                )
            if discovery.count_default is not None and returned == discovery.count_default:
                notes.append(f"response size equals the server's CountDefault ({returned}); the layer may be truncated")
            if envelope.matched_unknown:
                notes.append("server reports numberMatched as unknown; completeness could not be verified")
            break
        paths = self.raw_paths(path)
        meta = write_meta(
            path,
            {
                "source": self.source.model_dump(mode="json"),
                "crs": crs,
                "pages": page,
                "rows": total_rows,
                "bytes": total_bytes,
                "number_matched": number_matched,
                "notes": notes,
                "files": [p.name for p in paths],
            },
        )
        logger.info("Downloaded %s: %d features in %d page(s)", self.type_name, total_rows, page)
        return DownloadResult(
            paths=tuple(str(p) for p in paths),
            meta_path=str(meta),
            rows=total_rows,
            bytes=total_bytes,
            crs=crs,
            pages=page,
            notes=tuple(notes),
        )

    def _unchanged(self, path: Path) -> DownloadResult:
        """The server answered 304 for the first page: the previous download is still current."""
        meta = read_meta(path)
        paths = self.raw_paths(path)
        logger.info("%s unchanged on the server; keeping %d file(s)", self.type_name, len(paths))
        return DownloadResult(
            paths=tuple(str(p) for p in paths),
            meta_path=str(meta_path(path)),
            rows=meta.get("rows"),
            bytes=sum(p.stat().st_size for p in paths),
            crs=meta.get("crs"),
            pages=len(paths),
            notes=("unchanged since the previous download (HTTP 304)",),
            unchanged=True,
        )
