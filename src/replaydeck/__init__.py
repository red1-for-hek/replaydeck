"""Record LLM and agent runs, replay them offline, and find where behavior diverged."""

__version__ = "0.1.0"

from replaydeck.errors import (
    DriftError,
    IntegrityError,
    PartialRunError,
    RecordedToolError,
    RecordingError,
    ReplaydeckError,
    RunExistsError,
    RunNotFoundError,
    UnsafeReplayWarning,
    UnsupportedRequestError,
)
from replaydeck.record import record
from replaydeck.redact import Redactor, Rule
from replaydeck.replay import replay
from replaydeck.tools import tool
from replaydeck.transport import async_http_client, async_transport, http_client, transport

__all__ = [
    "DriftError",
    "IntegrityError",
    "PartialRunError",
    "RecordedToolError",
    "RecordingError",
    "Redactor",
    "ReplaydeckError",
    "Rule",
    "RunExistsError",
    "RunNotFoundError",
    "UnsafeReplayWarning",
    "UnsupportedRequestError",
    "async_http_client",
    "async_transport",
    "http_client",
    "record",
    "replay",
    "tool",
    "transport",
]
