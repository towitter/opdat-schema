"""The facade: discover → declared → sample → profile → analyze → diff, every stage timed."""

from dataclasses import dataclass
from pathlib import Path

from opendata_schema.core import drift
from opendata_schema.core.analyzer import analyze
from opendata_schema.core.profiler import profile
from opendata_schema.core.timing import Stopwatch
from opendata_schema.domain.errors import SchemaDriftError
from opendata_schema.domain.ports import SemanticEnricher, SourceConnector
from opendata_schema.domain.profile import DatasetProfile
from opendata_schema.domain.report import IntegrationReport
from opendata_schema.domain.source import Discovery
from opendata_schema.domain.structure import InferredStructure, SchemaDiff


@dataclass(frozen=True)
class IntegrationResult:
    discovery: Discovery
    profile: DatasetProfile
    structure: InferredStructure
    baseline: InferredStructure | None
    diff: SchemaDiff | None
    report: IntegrationReport

    @property
    def breaking(self) -> bool:
        return self.diff is not None and self.diff.breaking


def load_structure(path: Path) -> InferredStructure:
    return InferredStructure.model_validate_json(path.read_text(encoding="utf-8"))


def save_structure(structure: InferredStructure, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(structure.model_dump_json(indent=2), encoding="utf-8")
    return path


def integrate(
    connector: SourceConnector,
    baseline: Path | InferredStructure | None = None,
    *,
    sample_limit: int = 500,
    enricher: SemanticEnricher | None = None,
) -> IntegrationResult:
    """Run the integration stages on one source and compare with a baseline when given."""
    stopwatch = Stopwatch()
    with stopwatch.stage("discover") as stage:
        discovery = connector.discover()
        stage.rows = discovery.total_count
    with stopwatch.stage("declared") as stage:
        declared = connector.declared()
        stage.rows = len(declared) if declared else 0
        stage.note = "declared schema" if declared else "no declared schema"
    with stopwatch.stage("sample") as stage:
        sample = connector.fetch_sample(sample_limit)
        stage.rows = len(sample)
    with stopwatch.stage("profile") as stage:
        dataset_profile = profile(sample)
        stage.rows = len(dataset_profile.columns)
    with stopwatch.stage("analyze") as stage:
        structure = analyze(dataset_profile, declared)
        if enricher is not None:
            structure = enricher.enrich(dataset_profile, structure)
        stage.rows = len(structure.fields)

    previous = load_structure(baseline) if isinstance(baseline, Path) else baseline
    schema_diff: SchemaDiff | None = None
    if previous is not None:
        with stopwatch.stage("diff") as stage:
            schema_diff = drift.diff(previous, structure)
            stage.note = schema_diff.severity

    return IntegrationResult(
        discovery=discovery,
        profile=dataset_profile,
        structure=structure,
        baseline=previous,
        diff=schema_diff,
        report=stopwatch.report(connector.source),
    )


def format_diff(schema_diff: SchemaDiff) -> str:
    if not schema_diff.changes:
        return "no structural changes"
    lines = [f"{schema_diff.severity.upper()}: {len(schema_diff.changes)} change(s)"]
    for severity in ("breaking", "warning", "info"):
        for change in schema_diff.changes_of(severity):
            lines.append(f"  [{severity}] {change.message}")
    return "\n".join(lines)


def check(result: IntegrationResult, *, strict: bool = True) -> IntegrationResult:
    """Raise ``SchemaDriftError`` when the diff is breaking (or, with ``strict=False``, never)."""
    if strict and result.diff is not None and result.diff.breaking:
        raise SchemaDriftError(format_diff(result.diff), result.diff)
    return result
