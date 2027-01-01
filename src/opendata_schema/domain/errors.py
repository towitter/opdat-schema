"""Exception hierarchy: catch ``AdapterError`` for anything the adapter raises on purpose."""


class AdapterError(Exception):
    """Base class for all opendata_schema errors."""


class SourceUnavailableError(AdapterError):
    """The source could not be reached or answered with an error."""


class DiscoveryError(AdapterError):
    """The source's metadata could not be read, or the requested layer does not exist."""


class ProfilingError(AdapterError):
    """The sample could not be profiled."""


class UnsupportedCRSError(AdapterError):
    """The coordinate reference system is missing, unknown or not usable."""


class TruncatedResponseError(AdapterError):
    """The source returned fewer features than it reports to hold and offered no way to page."""


class SchemaDriftError(AdapterError):
    """The current structure differs from the baseline in a breaking way."""

    def __init__(self, message: str, diff: object) -> None:
        super().__init__(message)
        self.diff = diff
