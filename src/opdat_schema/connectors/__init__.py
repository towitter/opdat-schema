"""I/O adapters for open-data sources."""

from opdat_schema.connectors.gtfs import GtfsDeparturesConnector
from opdat_schema.connectors.http import HttpOptions
from opdat_schema.connectors.join import JoinedConnector
from opdat_schema.connectors.overpass import OverpassConnector, TagRule
from opdat_schema.connectors.raster import RasterConnector
from opdat_schema.connectors.tabular import TabularConnector
from opdat_schema.connectors.wfs import WfsConnector

__all__ = [
    "GtfsDeparturesConnector",
    "HttpOptions",
    "JoinedConnector",
    "OverpassConnector",
    "RasterConnector",
    "TabularConnector",
    "TagRule",
    "WfsConnector",
]
