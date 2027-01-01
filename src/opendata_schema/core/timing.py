"""A stopwatch that records named stages into ``StageTiming`` entries."""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from opendata_schema.domain.report import IntegrationReport, StageTiming
from opendata_schema.domain.source import SourceRef


class Stopwatch:
    def __init__(self) -> None:
        self.started_at = datetime.now(UTC)
        self._stages: list[StageTiming] = []

    @contextmanager
    def stage(self, name: str) -> Iterator["StageContext"]:
        context = StageContext()
        started = time.perf_counter()
        try:
            yield context
        finally:
            self._stages.append(
                StageTiming(
                    stage=name,
                    seconds=round(time.perf_counter() - started, 4),
                    rows=context.rows,
                    bytes=context.bytes,
                    note=context.note,
                )
            )

    @property
    def stages(self) -> tuple[StageTiming, ...]:
        return tuple(self._stages)

    def report(self, source: SourceRef) -> IntegrationReport:
        return IntegrationReport(source=source, started_at=self.started_at, stages=self.stages)


class StageContext:
    """Mutable holder a stage fills with what it processed."""

    def __init__(self) -> None:
        self.rows: int | None = None
        self.bytes: int | None = None
        self.note: str | None = None
