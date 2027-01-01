"""Coordinate reference system identifiers in their many spellings."""

import re

_EPSG_PATTERNS = (
    re.compile(r"^urn:ogc:def:crs:EPSG:[\d.]*:(\d+)$", re.IGNORECASE),
    re.compile(r"^https?://www\.opengis\.net/def/crs/EPSG/[\d.]+/(\d+)$", re.IGNORECASE),
    re.compile(r"^EPSG:+(\d+)$", re.IGNORECASE),
    re.compile(r"^(\d+)$"),
)
_CRS84 = {
    "urn:ogc:def:crs:ogc:1.3:crs84",
    "http://www.opengis.net/def/crs/ogc/1.3/crs84",
    "crs84",
    "ogc:crs84",
}
# Fallback knowledge when pyproj is not installed: common geographic and projected codes.
_GEOGRAPHIC_EPSG = {4326, 4258, 4269, 4230, 4314, 4171, 4167, 4283, 4674, 4612}
_PROJECTED_EPSG = {
    3857,
    3035,
    2056,
    27700,
    25828,
    25829,
    25830,
    25831,
    25832,
    25833,
    25834,
    25835,
    31466,
    31467,
    31468,
    31469,
}


def normalise_crs(value: str | None) -> str | None:
    """``urn:ogc:def:crs:EPSG::25833`` → ``EPSG:25833``; CRS84 variants → ``OGC:CRS84``; unknown text unchanged."""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    if text.lower() in _CRS84:
        return "OGC:CRS84"
    for pattern in _EPSG_PATTERNS:
        match = pattern.match(text)
        if match:
            return f"EPSG:{int(match.group(1))}"
    return text


def is_projected(crs: str | None) -> bool | None:
    """True for projected (metric) systems, False for geographic ones, None when unknown."""
    code = normalise_crs(crs)
    if code is None:
        return None
    if code == "OGC:CRS84":
        return False
    try:
        from pyproj import CRS

        return bool(CRS.from_user_input(code).is_projected)
    except ImportError:
        pass
    except Exception:  # pyproj raises CRSError for unknown codes
        return None
    if code.startswith("EPSG:"):
        number = int(code[5:])
        if number in _GEOGRAPHIC_EPSG:
            return False
        if number in _PROJECTED_EPSG or 32601 <= number <= 32660 or 32701 <= number <= 32760:
            return True
    return None
