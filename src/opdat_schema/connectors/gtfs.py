"""Departures per stop from a GTFS feed: the timetable of one service day, counted in a time window.

A GTFS zip holds the stops (``stops.txt``) and every scheduled stop event
(``stop_times.txt``, often millions of rows) but not the figure most analyses
want: how often does something leave from this stop? ``GtfsDeparturesConnector``
derives it. It picks a service day, resolves which trips run on it
(``calendar.txt``, ``calendar_dates.txt``, ``trips.txt``), streams
``stop_times.txt`` once and yields one row per stop with a point geometry.
"""

import csv
import datetime
import io
import logging
import shutil
import zipfile
from collections import Counter, defaultdict
from collections.abc import Iterator
from pathlib import Path
from typing import IO, Any

from opdat_schema.connectors.http import Http, HttpOptions, Progress, write_meta
from opdat_schema.domain.errors import DiscoveryError
from opdat_schema.domain.source import Discovery, DownloadResult, LayerInfo, RawDataset, SourceRef
from opdat_schema.domain.structure import FieldSpec

logger = logging.getLogger(__name__)
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
CRS = "OGC:CRS84"
FIELDS = (
    FieldSpec(name="stop_id", type="string", nullable=False, required=True, role="identifier", description="stop_id"),
    FieldSpec(name="stop_name", type="string", nullable=True, required=False, role="text", description="stop_name"),
    FieldSpec(
        name="parent_station",
        type="string",
        nullable=True,
        required=False,
        role="category",
        description="stop_id of the station the stop belongs to, when the feed groups platforms",
    ),
    FieldSpec(
        name="departures",
        type="integer",
        nullable=False,
        required=True,
        role="measure",
        description="Scheduled departures from the stop inside the time window on the service day",
    ),
    FieldSpec(
        name="departures_per_hour",
        type="number",
        nullable=False,
        required=True,
        role="measure",
        description="departures divided by the length of the time window in hours",
    ),
)


def _seconds(text: str) -> int | None:
    """``H:MM:SS`` as seconds after midnight of the service day (hours may exceed 23); None when unparseable."""
    parts = text.strip().split(":")
    if len(parts) != 3:
        return None
    try:
        hours, minutes, seconds = int(parts[0]), int(parts[1]), int(parts[2])
    except ValueError:
        return None
    return hours * 3600 + minutes * 60 + seconds


def _clock(text: str) -> int:
    parts = text.split(":")
    try:
        hours, minutes = int(parts[0]), int(parts[1]) if len(parts) > 1 else 0
    except ValueError:
        hours = -1
    if len(parts) > 2 or not 0 <= hours <= 48 or not 0 <= minutes < 60:
        raise DiscoveryError(f"window times must look like '07:00', not {text!r}")
    return hours * 3600 + minutes * 60


def _date(text: str) -> datetime.date:
    return datetime.datetime.strptime(text.strip(), "%Y%m%d").date()


class GtfsDeparturesConnector:
    """One row per stop of a GTFS feed with the number of departures in a time window.

    ``window`` is the half-open interval of departure times that count, as
    ``("07:00", "09:00")``. ``service_date`` fixes the day (``YYYY-MM-DD``); without
    it the connector takes the date of the given ``weekday`` on which the most trips
    run, the earliest such date on a tie, which skips public and school holidays
    without a calendar of them. The date used is written to the download's
    ``.meta.json`` and is available as ``last_service_date``.

    Counting rules: a stop event counts when its trip runs on the service day and
    its ``departure_time`` (``arrival_time`` when empty) lies in the window; the
    last stop of every trip is left out, because nothing departs from a terminus.
    Times belong to the service day, so ``25:10:00`` is not in a ``01:00`` window of
    the same day, and trips of the day before that run past midnight are not added.
    ``frequencies.txt`` is not expanded. Only boardable stops (``location_type``
    empty or ``0``) are returned; stops without a departure in the window have 0.
    """

    raw_format = "gtfs"

    def __init__(
        self,
        location: str | Path,
        *,
        window: tuple[str, str] = ("07:00", "09:00"),
        weekday: str = "tuesday",
        service_date: str | None = None,
        http: HttpOptions | None = None,
    ) -> None:
        self.location = str(location)
        self.is_remote = self.location.lower().startswith(("http://", "https://"))
        if len(window) != 2:
            raise DiscoveryError("window must be a (start, end) pair such as ('07:00', '09:00')")
        self.window = (str(window[0]), str(window[1]))
        self._start, self._end = _clock(self.window[0]), _clock(self.window[1])
        if self._end <= self._start:
            raise DiscoveryError("the window must end after it starts")
        if weekday.lower() not in WEEKDAYS:
            raise DiscoveryError(f"weekday must be one of {', '.join(WEEKDAYS)}")
        self.weekday = weekday.lower()
        try:
            self.service_date = None if service_date is None else datetime.date.fromisoformat(service_date)
        except ValueError as error:
            raise DiscoveryError(f"service_date must look like 2027-01-12, not {service_date!r}") from error
        self.last_service_date: datetime.date | None = None
        self.http_options = http or HttpOptions()
        self._http: Http | None = None

    @property
    def http(self) -> Http:
        if self._http is None:
            self._http = Http(self.http_options)
        return self._http

    @property
    def source(self) -> SourceRef:
        day = self.service_date.isoformat() if self.service_date else f"busiest {self.weekday}"
        return SourceRef(
            kind="gtfs",
            endpoint=self.location,
            layer="stop_departures",
            query=f"departures {self.window[0]}-{self.window[1]} on {day}",
        )

    def discover(self) -> Discovery:
        notes = ["one row per boardable stop; departures are counted from stop_times.txt"]
        if self.is_remote:
            notes.append("remote feed; the stop count is known after download")
        total = None if self.is_remote else len(self.read_file(Path(self.location)).rows)
        return Discovery(
            source=self.source,
            title=Path(self.location.split("?")[0]).name,
            layers=(LayerInfo(name="stop_departures", crs=CRS),),
            total_count=total,
            crs=CRS,
            output_formats=("gtfs",),
            supports_paging=False,
            notes=tuple(notes),
        )

    def declared(self) -> list[FieldSpec] | None:
        return list(FIELDS)

    # ------------------------------------------------------------------ reading

    def _table(self, archive: zipfile.ZipFile, name: str, required: bool = True) -> Iterator[dict[str, str]]:
        if name not in archive.namelist():
            if required:
                raise DiscoveryError(f"{self.location} is not a GTFS feed: {name} is missing")
            return
        with archive.open(name) as raw:
            reader = csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline=""))
            for row in reader:
                yield {key.strip(): (value or "").strip() for key, value in row.items() if key is not None}

    def _service_days(self, archive: zipfile.ZipFile) -> dict[datetime.date, set[str]]:
        """The services running on every date of the chosen weekday (or on ``service_date`` alone)."""
        wanted = self.service_date
        index = WEEKDAYS.index(self.weekday) if wanted is None else wanted.weekday()
        days: dict[datetime.date, set[str]] = defaultdict(set)
        for row in self._table(archive, "calendar.txt", required=False):
            if row.get(WEEKDAYS[index]) != "1":
                continue
            start, end = _date(row["start_date"]), _date(row["end_date"])
            if wanted is not None:
                if start <= wanted <= end:
                    days[wanted].add(row["service_id"])
                continue
            day = start + datetime.timedelta(days=(index - start.weekday()) % 7)
            while day <= end:
                days[day].add(row["service_id"])
                day += datetime.timedelta(days=7)
        for row in self._table(archive, "calendar_dates.txt", required=False):
            day = _date(row["date"])
            relevant = day == wanted if wanted is not None else day.weekday() == index
            if not relevant:
                continue
            if row.get("exception_type") == "1":
                days[day].add(row["service_id"])
            elif row.get("exception_type") == "2":
                days[day].discard(row["service_id"])
        return days

    def _aggregate(self, source: Path | IO[bytes], limit: int | None) -> RawDataset:
        try:
            archive = zipfile.ZipFile(source)
        except zipfile.BadZipFile as error:
            raise DiscoveryError(f"{self.location} is not a zip archive") from error
        with archive:
            service_of_trip: dict[str, str] = {}
            trips_per_service: Counter[str] = Counter()
            for row in self._table(archive, "trips.txt"):
                service_of_trip[row["trip_id"]] = row["service_id"]
                trips_per_service[row["service_id"]] += 1
            days = self._service_days(archive)
            if not days or not any(days.values()):
                raise DiscoveryError(f"{self.location}: no service runs on {self.service_date or self.weekday}")
            load = {day: sum(trips_per_service[service] for service in services) for day, services in days.items()}
            day = max(sorted(load), key=lambda candidate: load[candidate])
            active = days[day]
            running = {trip for trip, service in service_of_trip.items() if service in active}
            logger.info("GTFS service day %s: %d services, %d trips", day, len(active), len(running))

            departures: Counter[str] = Counter()
            final: dict[str, tuple[int, str | None]] = {}  # trip -> (highest stop_sequence, stop if it was counted)
            with archive.open(self._member(archive, "stop_times.txt")) as raw:
                reader = csv.reader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline=""))
                header = [name.strip() for name in next(reader, [])]
                try:
                    trip_at, stop_at = header.index("trip_id"), header.index("stop_id")
                    sequence_at, departure_at = header.index("stop_sequence"), header.index("departure_time")
                except ValueError as error:
                    raise DiscoveryError(f"{self.location}: stop_times.txt lacks a required column") from error
                arrival_at = header.index("arrival_time") if "arrival_time" in header else departure_at
                for record in reader:
                    trip = record[trip_at]
                    if trip not in running:
                        continue
                    seconds = _seconds(record[departure_at] or record[arrival_at])
                    counted = seconds is not None and self._start <= seconds < self._end
                    stop = record[stop_at]
                    try:
                        sequence = int(record[sequence_at])
                    except ValueError:
                        sequence = 0
                    last = final.get(trip)
                    if last is None or sequence >= last[0]:
                        final[trip] = (sequence, stop if counted else None)
                    if counted:
                        departures[stop] += 1
            for _, stop_or_none in final.values():
                if stop_or_none is not None:
                    departures[stop_or_none] -= 1

            hours = (self._end - self._start) / 3600
            rows: list[dict[str, Any]] = []
            geometries: list[dict[str, Any] | None] = []
            total = 0
            for row in self._table(archive, "stops.txt"):
                if row.get("location_type", "") not in ("", "0"):
                    continue
                total += 1
                if limit is not None and len(rows) >= limit:
                    continue
                count = departures.get(row["stop_id"], 0)
                rows.append(
                    {
                        "stop_id": row["stop_id"],
                        "stop_name": row.get("stop_name") or None,
                        "parent_station": row.get("parent_station") or None,
                        "departures": count,
                        "departures_per_hour": round(count / hours, 3),
                    }
                )
                try:
                    point = [float(row["stop_lon"]), float(row["stop_lat"])]
                except (KeyError, ValueError):
                    geometries.append(None)
                else:
                    geometries.append({"type": "Point", "coordinates": point})
        self.last_service_date = day
        return RawDataset(
            source=self.source,
            rows=rows,
            sampled=len(rows) < total,
            total_count=total,
            geometry_column="geometry",
            crs=CRS,
            geometries=geometries,
            columns=tuple(spec.name for spec in FIELDS),
        )

    def _member(self, archive: zipfile.ZipFile, name: str) -> str:
        if name not in archive.namelist():
            raise DiscoveryError(f"{self.location} is not a GTFS feed: {name} is missing")
        return name

    def fetch_sample(self, limit: int = 500) -> RawDataset:
        """The first ``limit`` stops. The whole timetable is still read, and a remote feed is fetched into memory."""
        if not self.is_remote:
            return self._aggregate(Path(self.location), limit)
        return self._aggregate(io.BytesIO(self.http._send("GET", self.location).content), limit)

    def read_file(self, path: Path) -> RawDataset:
        return self._aggregate(path, limit=None)

    # ---------------------------------------------------------------- download

    def raw_paths(self, path: Path) -> list[Path]:
        return [path] if path.is_file() else []

    def download(self, path: Path, progress: Progress | None = None) -> DownloadResult:
        unchanged = False
        if self.is_remote:
            downloaded = self.http.download("GET", self.location, path, progress=progress)
            size, unchanged = downloaded.bytes, downloaded.unchanged
        else:
            source_path = Path(self.location)
            if source_path.resolve() != path.resolve():
                path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source_path, path)
            size = path.stat().st_size
        dataset = self.read_file(path)
        assert self.last_service_date is not None
        meta = write_meta(
            path,
            {
                "source": self.source.model_dump(mode="json"),
                "crs": dataset.crs,
                "rows": len(dataset.rows),
                "bytes": size,
                "files": [path.name],
                "service_date": self.last_service_date.isoformat(),
                "window": list(self.window),
                "unchanged": unchanged,
            },
        )
        return DownloadResult(
            paths=(str(path),),
            meta_path=str(meta),
            rows=len(dataset.rows),
            bytes=size,
            crs=dataset.crs,
            unchanged=unchanged,
        )
