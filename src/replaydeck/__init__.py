"""Record LLM and agent runs, replay them offline, and find where behavior diverged."""

__version__ = "0.2.0"

from typing import TYPE_CHECKING, Any

from replaydeck.counterfactual import fork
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

if TYPE_CHECKING:
    from replaydeck.httpx2_transport import async_httpx2_client, httpx2_client
    from replaydeck.mcp import McpTools

__all__ = [
    "DriftError",
    "IntegrityError",
    "McpTools",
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
    "async_httpx2_client",
    "async_transport",
    "fork",
    "http_client",
    "httpx2_client",
    "record",
    "replay",
    "tool",
    "transport",
]


def __getattr__(name: str) -> Any:
    """Import what needs the optional ``httpx2`` or ``mcp`` library on first use."""
    if name in ("httpx2_client", "async_httpx2_client"):
        from replaydeck import httpx2_transport

        return getattr(httpx2_transport, name)
    if name == "McpTools":
        from replaydeck.mcp import McpTools

        return McpTools
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
