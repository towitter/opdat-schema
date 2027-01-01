"""HTTP plumbing shared by all connectors: retries, streaming downloads, sidecar metadata."""

import json
import logging
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from tenacity import Retrying, retry_if_exception, stop_after_attempt, wait_exponential

from odadapter.domain.base import Model
from odadapter.domain.errors import SourceUnavailableError

logger = logging.getLogger(__name__)
CHUNK_SIZE = 1024 * 1024


def _package_version() -> str:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("odadapter")
    except PackageNotFoundError:  # pragma: no cover
        return "0.0.0"


Progress = Callable[[int, int | None], None]


class HttpOptions(Model):
    """Per-connector network settings. Pass your own User-Agent: many public APIs require one."""

    timeout: float = 60.0
    user_agent: str = f"odadapter/{_package_version()} (+https://pypi.org/project/odadapter/)"
    retries: int = 3
    backoff_seconds: float = 1.0


def _retryable(error: BaseException) -> bool:
    if isinstance(error, httpx.TransportError):
        return True
    return isinstance(error, httpx.HTTPStatusError) and (
        error.response.status_code >= 500 or error.response.status_code == 429
    )


class Http:
    """A thin, retrying wrapper around ``httpx.Client``."""

    def __init__(self, options: HttpOptions | None = None) -> None:
        self.options = options or HttpOptions()
        self._client = httpx.Client(
            timeout=httpx.Timeout(self.options.timeout, connect=min(self.options.timeout, 30.0)),
            headers={"User-Agent": self.options.user_agent},
            follow_redirects=True,
        )

    def close(self) -> None:
        self._client.close()

    def _send(self, method: str, url: str, *, stream: bool = False, **kwargs: Any) -> httpx.Response:
        try:
            for attempt in Retrying(
                stop=stop_after_attempt(max(1, self.options.retries)),
                wait=wait_exponential(multiplier=self.options.backoff_seconds, max=30),
                retry=retry_if_exception(_retryable),
                reraise=True,
            ):
                with attempt:
                    request = self._client.build_request(method, url, **kwargs)
                    response = self._client.send(request, stream=stream)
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
    ) -> int:
        """Stream a response to ``path`` via a ``.part`` file and an atomic rename; returns bytes written."""
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(f".{path.name}.part")
        written = 0
        try:
            response = self._send(method, url, stream=True, params=params, data=data)
            try:
                length = response.headers.get("Content-Length")
                total = int(length) if length and length.isdigit() else None
                with partial.open("wb") as output:
                    for chunk in response.iter_bytes(CHUNK_SIZE):
                        output.write(chunk)
                        written += len(chunk)
                        if progress is not None:
                            progress(written, total)
            finally:
                response.close()
            partial.replace(path)
        except BaseException:
            partial.unlink(missing_ok=True)
            raise
        logger.info("Downloaded %s (%d bytes)", path, written)
        return written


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
