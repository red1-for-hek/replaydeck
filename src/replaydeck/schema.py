"""The shape of everything stored on disk. See docs/adr/ADR-001-run-format.md."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

SCHEMA_VERSION = 1

CallKind = Literal["llm", "tool"]


class StoredModel(BaseModel):
    """Base for stored data: unknown fields are errors, and instances are read-only."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class ToolCall(StoredModel):
    """A tool the model asked for. ``arguments`` is JSON text, exactly as the model wrote it."""

    id: str | None = None
    name: str
    arguments: str


class Usage(StoredModel):
    """Token counts reported by the provider; ``None`` when it did not report them."""

    input_tokens: int | None = None
    output_tokens: int | None = None


class LLMSummary(StoredModel):
    """A model response in one shape shared by all providers."""

    model: str | None = None
    text: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    finish_reason: str | None = None
    usage: Usage = Field(default_factory=Usage)


class ErrorInfo(StoredModel):
    """An exception reduced to plain data. Classes are never imported from a recording."""

    error_type: str
    message: str
    builtin: bool = False


class Event(StoredModel):
    """One event of a streamed response. ``json_data`` says whether ``data`` was JSON or text."""

    data: JsonValue
    json_data: bool = True
    name: str | None = None


class HttpOutcome(StoredModel):
    """A complete (not streamed) HTTP response."""

    type: Literal["http"] = "http"
    status: int
    headers: dict[str, str]
    body: JsonValue
    json_body: bool = True


class StreamOutcome(StoredModel):
    """A streamed HTTP response and how it ended.

    ``ended`` is ``complete`` when the server finished, ``closed`` when the program stopped
    reading first, and ``error`` when the connection broke.
    """

    type: Literal["stream"] = "stream"
    status: int
    headers: dict[str, str]
    events: list[Event]
    ended: Literal["complete", "closed", "error"]
    error: ErrorInfo | None = None


class ToolOutcome(StoredModel):
    """The value a tool returned."""

    type: Literal["result"] = "result"
    value: JsonValue


class ErrorOutcome(StoredModel):
    """The call raised an exception instead of returning."""

    type: Literal["error"] = "error"
    error: ErrorInfo


Outcome = Annotated[
    HttpOutcome | StreamOutcome | ToolOutcome | ErrorOutcome, Field(discriminator="type")
]


class CallRecord(StoredModel):
    """One line of ``calls.jsonl``: a completed call to a model or a tool."""

    seq: int = Field(ge=0)
    kind: CallKind
    name: str
    request: dict[str, JsonValue]
    request_hash: str
    outcome: Outcome
    outcome_hash: str
    summary: LLMSummary | None = None
    attempt: int = Field(default=1, ge=1)
    started_at: str
    duration_ms: int = Field(ge=0)

    @property
    def failed(self) -> bool:
        """True for exceptions, broken streams and HTTP error statuses."""
        outcome = self.outcome
        if isinstance(outcome, HttpOutcome):
            return outcome.status >= 400
        if isinstance(outcome, StreamOutcome):
            return outcome.ended == "error"
        return isinstance(outcome, ErrorOutcome)


class RunManifest(StoredModel):
    """The summary stored next to the calls."""

    schema_version: int = SCHEMA_VERSION
    run: str
    created_at: str
    replaydeck_version: str
    models: list[str]
    call_count: int
    usage: Usage
    redactions: dict[str, int]
    redaction_fingerprint: str
    metadata: dict[str, str]
    content_hash: str


class Run(StoredModel):
    """A run loaded into memory."""

    manifest: RunManifest
    calls: list[CallRecord]
