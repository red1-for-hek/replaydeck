"""The shape of everything stored on disk. See docs/adr/ADR-001-run-format.md."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

SCHEMA_VERSION = 2
READABLE_VERSIONS = (1, 2)

CallKind = Literal["llm", "tool"]
RunStatus = Literal["complete", "partial"]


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


class Edit(StoredModel):
    """A recorded tool result that was replaced by hand."""

    seq: int = Field(ge=0)
    tool: str
    kind: Literal["result", "error", "canary"]


class Derivation(StoredModel):
    """Where a run came from when it is not a plain recording. See ADR-003.

    The first ``forked_at`` calls were copied from ``source`` and the rest was live.
    """

    source: str
    source_hash: str | None
    edits: list[Edit] = Field(default_factory=list)
    forked_at: int | None = None
    canary: str | None = None


class RunManifest(StoredModel):
    """The summary stored next to the calls.

    ``partial`` means that recording has not ended normally. ``stopped_by`` then says why, unless
    the process was killed before it could. Version 1 files have none of the
    optional fields.
    """

    schema_version: int = SCHEMA_VERSION
    run: str
    status: RunStatus = "complete"
    stopped_by: ErrorInfo | None = None
    derived_from: Derivation | None = None
    created_at: str
    replaydeck_version: str
    models: list[str]
    call_count: int
    usage: Usage
    redactions: dict[str, int]
    redaction_fingerprint: str
    metadata: dict[str, str]
    content_hash: str | None


class Run(StoredModel):
    """A run loaded into memory.

    ``after_gap`` is only used for partial runs. It holds calls that finished although an earlier
    parallel call never did, so their place in the order cannot be relied on.
    """

    manifest: RunManifest
    calls: list[CallRecord]
    after_gap: list[CallRecord] = Field(default_factory=list)

    @property
    def partial(self) -> bool:
        return self.manifest.status == "partial"

    @property
    def stop_reason(self) -> str:
        """Why a partial run ended, in words."""
        error = self.manifest.stopped_by
        return f"{error.error_type}: {error.message}" if error else "the process ended abruptly"


def describe_origin(manifest: RunManifest) -> str | None:
    """Say in words that a run is not a plain recording, or return ``None`` if it is one."""
    derived = manifest.derived_from
    if derived is None:
        return None
    edits = ", ".join(f"{edit.kind} of call #{edit.seq} ({edit.tool})" for edit in derived.edits)
    parts = [f"SIMULATION with an edited {edits}"] if edits else []
    if derived.forked_at is not None:
        parts.append(f"FORK, live from call #{derived.forked_at}")
    return f"{'; '.join(parts) or 'copy'}; based on {derived.source!r}"


def total_usage(usages: list[Usage]) -> Usage:
    """Add up token counts. The total stays ``None`` when no call reported any."""
    inputs = [usage.input_tokens for usage in usages if usage.input_tokens is not None]
    outputs = [usage.output_tokens for usage in usages if usage.output_tokens is not None]
    return Usage(
        input_tokens=sum(inputs) if inputs else None,
        output_tokens=sum(outputs) if outputs else None,
    )
