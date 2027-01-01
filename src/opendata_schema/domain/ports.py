"""The interfaces between layers. Implementations are duck-typed; ``isinstance`` checks work at runtime."""

from pathlib import Path
from typing import Protocol, runtime_checkable

from opendata_schema.domain.profile import DatasetProfile
from opendata_schema.domain.source import Discovery, DownloadResult, RawDataset, SourceRef
from opendata_schema.domain.structure import FieldSpec, InferredStructure


@runtime_checkable
class SourceConnector(Protocol):
    """Everything I/O: talks to one dataset at one source.

    ``raw_format`` names the format ``download()`` writes (``geojson``, ``overpass-json``,
    ``csv``, ``json``) so readers in optional extras can open the files.
    """

    @property
    def raw_format(self) -> str: ...

    @property
    def source(self) -> SourceRef: ...

    def discover(self) -> Discovery: ...

    def declared(self) -> list[FieldSpec] | None: ...

    def fetch_sample(self, limit: int = 500) -> RawDataset: ...

    def download(self, path: Path) -> DownloadResult: ...

    def raw_paths(self, path: Path) -> list[Path]: ...


@runtime_checkable
class SchemaEmitter(Protocol):
    format_name: str

    def emit(self, structure: InferredStructure) -> str: ...


@runtime_checkable
class SemanticEnricher(Protocol):
    """Optional plug-in that may rename, describe or re-role fields; the core never depends on one."""

    def enrich(self, profile: DatasetProfile, structure: InferredStructure) -> InferredStructure: ...
