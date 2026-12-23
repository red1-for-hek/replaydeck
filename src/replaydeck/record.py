"""Record a run. See the "Record" section of docs/adr/ADR-002-determinism-contract.md."""

import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from replaydeck import __version__
from replaydeck.errors import RecordingError, ReplaydeckError, RunExistsError
from replaydeck.hashing import outcome_hash, request_hash, run_hash
from replaydeck.providers import Provider
from replaydeck.redact import Redactor
from replaydeck.schema import (
    CallKind,
    CallRecord,
    ErrorInfo,
    ErrorOutcome,
    HttpOutcome,
    LLMSummary,
    Outcome,
    Run,
    RunManifest,
    StreamOutcome,
    ToolOutcome,
    Usage,
)
from replaydeck.session import activate, timestamp
from replaydeck.store import DEFAULT_ROOT, RunStore


@dataclass
class PendingCall:
    """A call that has started but not finished."""

    seq: int
    kind: CallKind
    name: str
    request: dict[str, Any]
    provider: Provider | None
    started_at: str = field(default_factory=timestamp)
    started: float = field(default_factory=time.perf_counter)


class Recorder:
    """Collects calls in memory. Everything it keeps has already been redacted."""

    def __init__(self, name: str, redactor: Redactor, metadata: Mapping[str, str]) -> None:
        self.name = name
        self.redactor = redactor
        self._metadata = dict(metadata)
        self._known_at_start = redactor.known_secret_count
        self._created_at = timestamp()
        self._lock = threading.Lock()
        self._started = 0
        self._calls: dict[int, CallRecord] = {}
        self._open_streams: dict[int, Callable[[], None]] = {}
        self._failure: ReplaydeckError | None = None

    def begin(
        self,
        kind: CallKind,
        name: str,
        request: dict[str, Any],
        provider: Provider | None = None,
    ) -> PendingCall:
        """Reserve the next position. Calls are numbered in the order they start."""
        with self._lock:
            seq = self._started
            self._started += 1
            return PendingCall(seq, kind, name, self.redactor.value(request), provider)

    def finish(self, call: PendingCall, outcome: Outcome) -> None:
        """Store what the call produced."""
        duration_ms = round((time.perf_counter() - call.started) * 1000)
        with self._lock:
            outcome = redact_outcome(self.redactor, outcome)
            self._open_streams.pop(call.seq, None)
            self._calls[call.seq] = CallRecord(
                seq=call.seq,
                kind=call.kind,
                name=call.name,
                request=call.request,
                request_hash=request_hash(call.name, call.request),
                outcome=outcome,
                outcome_hash=outcome_hash(outcome),
                summary=call.provider.summarize(outcome) if call.provider else None,
                started_at=call.started_at,
                duration_ms=duration_ms,
            )

    def track_stream(self, call: PendingCall, close: Callable[[], None]) -> None:
        """Remember an open stream, in case the program never closes it."""
        self._open_streams[call.seq] = close

    def fail(self, error: ReplaydeckError) -> None:
        """Remember why this run cannot be saved, even if the program hides the exception."""
        self._failure = self._failure or error

    def build_run(self) -> Run:
        """Turn the collected calls into a run, or explain why that is not possible."""
        for close in list(self._open_streams.values()):
            close()
        if self._failure:
            raise self._failure
        if len(self._calls) != self._started:
            missing = min(set(range(self._started)) - set(self._calls))
            raise RecordingError(
                f"call #{missing} was cancelled before it finished, so the run was not saved"
            )
        calls = [self._calls[seq] for seq in sorted(self._calls)]
        if self.redactor.known_secret_count > self._known_at_start:
            calls = [self._clean_again(call) for call in calls]
        calls = _number_attempts(calls)
        summaries = [call.summary for call in calls if call.summary]
        return Run(
            manifest=RunManifest(
                run=self.name,
                created_at=self._created_at,
                replaydeck_version=__version__,
                models=sorted({summary.model for summary in summaries if summary.model}),
                call_count=len(calls),
                usage=total_usage([summary.usage for summary in summaries]),
                redactions=dict(sorted(self.redactor.counts.items())),
                redaction_fingerprint=self.redactor.fingerprint,
                metadata=self.redactor.value(self._metadata),
                content_hash=run_hash(calls),
            ),
            calls=calls,
        )

    def _clean_again(self, call: CallRecord) -> CallRecord:
        """Remove secrets that were only learned after this call, such as an API key."""
        request = self.redactor.value(call.request)
        outcome = redact_outcome(self.redactor, call.outcome)
        summary = call.summary.model_dump() if call.summary else None
        return call.model_copy(
            update={
                "request": request,
                "request_hash": request_hash(call.name, request),
                "outcome": outcome,
                "outcome_hash": outcome_hash(outcome),
                "summary": LLMSummary.model_validate(self.redactor.value(summary))
                if summary
                else None,
            }
        )


@contextmanager
def record(
    name: str,
    *,
    root: str | Path = DEFAULT_ROOT,
    overwrite: bool = False,
    metadata: Mapping[str, str] | None = None,
    redactor: Redactor | None = None,
) -> Iterator[Recorder]:
    """Record every model and tool call made inside the ``with`` block.

    The run is saved when the block ends normally. If the block raises, nothing is saved and an
    existing run with the same name is left alone. Also works as a decorator on a normal function.
    """
    store = RunStore(root)
    if store.exists(name) and not overwrite:
        raise RunExistsError(
            f"run {name!r} already exists in {root}; choose another name or allow overwriting"
        )
    redactor = redactor or Redactor()
    redactor.add_environment_secrets()
    recorder = Recorder(name, redactor, metadata or {})
    with activate(recorder):
        yield recorder
        run = recorder.build_run()
    store.save(run, overwrite=overwrite)


def redact_outcome(redactor: Redactor, outcome: Outcome) -> Outcome:
    """Return a copy of an outcome with secrets removed from every part of it."""
    if isinstance(outcome, ToolOutcome):
        return ToolOutcome(value=redactor.value(outcome.value))
    if isinstance(outcome, ErrorOutcome):
        return ErrorOutcome(error=_redact_error(redactor, outcome.error))
    headers = {name: redactor.text(value) for name, value in outcome.headers.items()}
    if isinstance(outcome, HttpOutcome):
        return outcome.model_copy(update={"headers": headers, "body": redactor.value(outcome.body)})
    cleaned = redactor.stream([event.data for event in outcome.events])
    events = [
        event.model_copy(update={"data": data})
        for event, data in zip(outcome.events, cleaned, strict=True)
    ]
    error = _redact_error(redactor, outcome.error) if outcome.error else None
    return StreamOutcome(
        status=outcome.status, headers=headers, events=events, ended=outcome.ended, error=error
    )


def _redact_error(redactor: Redactor, error: ErrorInfo) -> ErrorInfo:
    return error.model_copy(update={"message": redactor.text(error.message)})


def describe_error(error: Exception) -> ErrorInfo:
    """Reduce an exception to its class name and message."""
    only_text = len(error.args) == 1 and isinstance(error.args[0], str)
    return ErrorInfo(
        error_type=type(error).__name__,
        message=error.args[0] if only_text else str(error),
        builtin=type(error).__module__ == "builtins",
    )


def _number_attempts(calls: list[CallRecord]) -> list[CallRecord]:
    """Mark a model call as a retry when it repeats a request that has just failed."""
    numbered: list[CallRecord] = []
    for call in calls:
        previous = numbered[-1] if numbered else None
        if (
            previous
            and call.kind == "llm"
            and previous.failed
            and previous.request_hash == call.request_hash
        ):
            call = call.model_copy(update={"attempt": previous.attempt + 1})
        numbered.append(call)
    return numbered


def total_usage(usages: list[Usage]) -> Usage:
    """Add up token counts. The total stays ``None`` when no call reported any."""
    inputs = [usage.input_tokens for usage in usages if usage.input_tokens is not None]
    outputs = [usage.output_tokens for usage in usages if usage.output_tokens is not None]
    return Usage(
        input_tokens=sum(inputs) if inputs else None,
        output_tokens=sum(outputs) if outputs else None,
    )
