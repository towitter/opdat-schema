"""HTTP plumbing shared by all connectors: retries, Retry-After, conditional downloads, sidecar metadata."""

import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import httpx
from tenacity import RetryCallState, Retrying, retry_if_exception, stop_after_attempt, wait_exponential

from opendata_schema.domain.base import Model
from opendata_schema.domain.errors import SourceUnavailableError

logger = logging.getLogger(__name__)
CHUNK_SIZE = 1024 * 1024
MAX_RETRY_AFTER_SECONDS = 120.0


def _package_version() -> str:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("opendata-schema")
    except PackageNotFoundError:  # pragma: no cover
        return "0.0.0"


Progress = Callable[[int, int | None], None]


class HttpOptions(Model):
    """Per-connector network settings. Pass your own User-Agent: many public APIs require one."""

    timeout: float = 60.0
    user_agent: str = f"opendata-schema/{_package_version()} (+https://pypi.org/project/opendata-schema/)"
    retries: int = 3
    backoff_seconds: float = 1.0
    conditional: bool = True  # send If-None-Match / If-Modified-Since when a previous download left validators


@dataclass(frozen=True)
class Downloaded:
    """Outcome of ``Http.download``; ``unchanged`` means the server answered 304 and the file was kept."""

    bytes: int
    unchanged: bool = False
    etag: str | None = None
    last_modified: str | None = None


def _retryable(error: BaseException) -> bool:
    if isinstance(error, httpx.TransportError):
        return True
    return isinstance(error, httpx.HTTPStatusError) and (
        error.response.status_code >= 500 or error.response.status_code == 429
    )


def parse_retry_after(value: str | None, now: datetime | None = None) -> float | None:
    """Seconds to wait from a ``Retry-After`` header (delta-seconds or HTTP-date); None when absent or invalid."""
    if not value:
        return None
    text = value.strip()
    if text.isdigit():
        return float(text)
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - (now or datetime.now(UTC))).total_seconds())


def validators_path(path: Path) -> Path:
    return path.with_name(f"{path.name}.http.json")


def read_validators(path: Path) -> dict[str, str]:
    target = validators_path(path)
    if not target.is_file():
        return {}
    loaded = json.loads(target.read_text(encoding="utf-8"))
    return {k: str(v) for k, v in loaded.items() if isinstance(loaded, dict) and v}


class Http:
    """A thin, retrying wrapper around ``httpx.Client``.

    Retries transport errors, 5xx and 429 with exponential backoff, honouring a
    ``Retry-After`` header (capped at two minutes) when the server sends one.
    """

    def __init__(self, options: HttpOptions | None = None) -> None:
        self.options = options or HttpOptions()
        self._client = httpx.Client(
            timeout=httpx.Timeout(self.options.timeout, connect=min(self.options.timeout, 30.0)),
            headers={"User-Agent": self.options.user_agent},
            follow_redirects=True,
        )
        self._backoff = wait_exponential(multiplier=self.options.backoff_seconds, max=30)

    def close(self) -> None:
        self._client.close()

    def _wait(self, retry_state: RetryCallState) -> float:
        outcome = retry_state.outcome
        if outcome is not None and outcome.failed:
            error = outcome.exception()
            if isinstance(error, httpx.HTTPStatusError):
                delay = parse_retry_after(error.response.headers.get("Retry-After"))
                if delay is not None:
                    return min(delay, MAX_RETRY_AFTER_SECONDS)
        return float(self._backoff(retry_state))

    def _send(self, method: str, url: str, *, stream: bool = False, **kwargs: Any) -> httpx.Response:
        try:
            for attempt in Retrying(
                stop=stop_after_attempt(max(1, self.options.retries)),
                wait=self._wait,
                retry=retry_if_exception(_retryable),
                reraise=True,
            ):
                with attempt:
                    request = self._client.build_request(method, url, **kwargs)
                    response = self._client.send(request, stream=stream)
                    if response.status_code == 304:
                        return response
                    try:
                        response.raise_for_status()
                    except httpx.HTTPStatusError:
                        response.close()
                        raise
                    return response
        except httpx.HTTPError as error:
            raise SourceUnavailableError(f"{method} {url}: {error}") from error
        raise SourceUnavailableError(f"{method} {url}: no response")  # pragma: no cover

    def get_text(self, url: str, params: Mapping[str, str] | None = None) -> str:
        return self._send("GET", url, params=params).text

    def get_json(self, url: str, params: Mapping[str, str] | None = None) -> Any:
        return self._send("GET", url, params=params).json()

    def post_json(self, url: str, data: Mapping[str, str]) -> Any:
        return self._send("POST", url, data=data).json()

    def download(
        self,
        method: str,
        url: str,
        path: Path,
        *,
        params: Mapping[str, str] | None = None,
        data: Mapping[str, str] | None = None,
        progress: Progress | None = None,
        conditional: bool | None = None,
    ) -> Downloaded:
        """Stream a response to ``path`` via a ``.part`` file and an atomic rename.

        For GET requests, when ``path`` exists and an earlier download stored an ETag or
        Last-Modified in ``<path>.http.json``, the request is conditional and a 304 leaves
        the file untouched (``Downloaded.unchanged``).
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        use_conditional = self.options.conditional if conditional is None else conditional
        headers: dict[str, str] = {}
        if use_conditional and method.upper() == "GET" and path.is_file():
            validators = read_validators(path)
            if validators.get("etag"):
                headers["If-None-Match"] = validators["etag"]
            if validators.get("last_modified"):
                headers["If-Modified-Since"] = validators["last_modified"]

        partial = path.with_name(f".{path.name}.part")
        written = 0
        try:
            response = self._send(method, url, stream=True, params=params, data=data, headers=headers or None)
            try:
                if response.status_code == 304:
                    logger.info("Unchanged on the server: %s", path)
                    stored = read_validators(path)
                    return Downloaded(path.stat().st_size, True, stored.get("etag"), stored.get("last_modified"))
                length = response.headers.get("Content-Length")
                total = int(length) if length and length.isdigit() else None
                with partial.open("wb") as output:
                    for chunk in response.iter_bytes(CHUNK_SIZE):
                        output.write(chunk)
                        written += len(chunk)
                        if progress is not None:
                            progress(written, total)
                etag = response.headers.get("ETag")
                last_modified = response.headers.get("Last-Modified")
            finally:
                response.close()
            partial.replace(path)
        except BaseException:
            partial.unlink(missing_ok=True)
            raise
        self._store_validators(path, etag, last_modified)
        logger.info("Downloaded %s (%d bytes)", path, written)
        return Downloaded(written, False, etag, last_modified)

    @staticmethod
    def _store_validators(path: Path, etag: str | None, last_modified: str | None) -> None:
        target = validators_path(path)
        if etag or last_modified:
            target.write_text(json.dumps({"etag": etag, "last_modified": last_modified}), encoding="utf-8")
        else:
            target.unlink(missing_ok=True)


def meta_path(path: Path) -> Path:
    return path.with_name(f"{path.name}.meta.json")


def write_meta(path: Path, payload: Mapping[str, Any]) -> Path:
    """Write the ``<file>.meta.json`` sidecar that accompanies every download."""
    target = meta_path(path)
    body = {"written_at_utc": datetime.now(UTC).isoformat(), **payload}
    target.write_text(json.dumps(body, indent=2, ensure_ascii=False), encoding="utf-8")
    return target


def read_meta(path: Path) -> dict[str, Any]:
    target = meta_path(path)
    if not target.is_file():
        return {}
    loaded = json.loads(target.read_text(encoding="utf-8"))
    return dict(loaded) if isinstance(loaded, dict) else {}
