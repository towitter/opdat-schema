"""Timing of every integration stage, so integration speed is measured, not estimated."""

from datetime import datetime

from opendata_schema.domain.base import Model
from opendata_schema.domain.source import SourceRef


class StageTiming(Model):
    stage: str
    seconds: float
    rows: int | None = None
    bytes: int | None = None
    note: str | None = None


class IntegrationReport(Model):
    source: SourceRef
    started_at: datetime
    stages: tuple[StageTiming, ...]

    @property
    def total_seconds(self) -> float:
        return sum(stage.seconds for stage in self.stages)

    def stage(self, name: str) -> StageTiming:
        for timing in self.stages:
            if timing.stage == name:
                return timing
        raise KeyError(name)
