"""opdat_schema: discover, profile, structure and drift-check open (geo)data sources.

Typical use::

    from opdat_schema import WfsConnector, integrate, check
    result = integrate(WfsConnector(url, "ns:layer"), baseline=Path("layer.structure.json"))
    check(result)            # raises SchemaDriftError on breaking drift
    result.structure.fields  # typed fields with provider documentation
"""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("opdat-schema")
except PackageNotFoundError:  # pragma: no cover
    __version__ = "0.0.0"

from opdat_schema.connectors import (  # noqa: E402
    GtfsDeparturesConnector,
    HttpOptions,
    JoinedConnector,
    OverpassConnector,
    RasterConnector,
    TabularConnector,
    TagRule,
    WfsConnector,
)
from opdat_schema.core.drift import diff  # noqa: E402
from opdat_schema.domain.errors import (  # noqa: E402
    AdapterError,
    DiscoveryError,
    ProfilingError,
    SchemaDriftError,
    SourceUnavailableError,
    TruncatedResponseError,
    UnsupportedCRSError,
)
from opdat_schema.domain.ports import SchemaEmitter, SemanticEnricher, SourceConnector  # noqa: E402
from opdat_schema.domain.profile import DatasetProfile  # noqa: E402
from opdat_schema.domain.report import IntegrationReport  # noqa: E402
from opdat_schema.domain.source import Discovery, RawDataset, SourceRef  # noqa: E402
from opdat_schema.domain.structure import FieldSpec, InferredStructure, SchemaDiff  # noqa: E402
from opdat_schema.pipeline import IntegrationResult, check, integrate, load_structure, save_structure  # noqa: E402

__all__ = [
    "AdapterError",
    "DatasetProfile",
    "Discovery",
    "DiscoveryError",
    "FieldSpec",
    "GtfsDeparturesConnector",
    "HttpOptions",
    "InferredStructure",
    "IntegrationReport",
    "IntegrationResult",
    "JoinedConnector",
    "OverpassConnector",
    "ProfilingError",
    "RasterConnector",
    "RawDataset",
    "SchemaDiff",
    "SchemaDriftError",
    "SchemaEmitter",
    "SemanticEnricher",
    "SourceConnector",
    "SourceRef",
    "SourceUnavailableError",
    "TabularConnector",
    "TagRule",
    "TruncatedResponseError",
    "UnsupportedCRSError",
    "WfsConnector",
    "__version__",
    "check",
    "diff",
    "integrate",
    "load_structure",
    "save_structure",
]
