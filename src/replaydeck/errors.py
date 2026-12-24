"""Every error replaydeck raises on purpose."""


class ReplaydeckError(Exception):
    """Base class, so callers can catch everything from this package at once."""


class RunNotFoundError(ReplaydeckError):
    """The named run does not exist in the store."""


class RunExistsError(ReplaydeckError):
    """The run already exists and overwriting was not requested."""


class RecordingError(ReplaydeckError):
    """Something happened that cannot be recorded faithfully."""


class UnsupportedRequestError(ReplaydeckError):
    """A request was sent to an endpoint that no provider adapter understands."""


class DriftError(ReplaydeckError):
    """The program no longer does what the recording says it did."""


class IntegrityError(DriftError):
    """A recorded file does not match its stored hashes."""


class PartialRunError(DriftError):
    """The recording stopped early, so it cannot answer or confirm anything after that point."""


class RecordedToolError(ReplaydeckError):
    """Stands in for a recorded tool exception whose class is not a Python built-in."""

    def __init__(self, error_type: str, message: str) -> None:
        super().__init__(f"{error_type}: {message}")
        self.error_type = error_type
        self.message = message


class UnsafeReplayWarning(UserWarning):
    """Shown when replay is allowed to run tools for real."""
