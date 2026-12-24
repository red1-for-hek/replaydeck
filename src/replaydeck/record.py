"""Record a run. See the "Record" section of docs/adr/ADR-002-determinism-contract.md."""

import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from replaydeck import __version__
from replaydeck.errors import RecordingError, ReplaydeckError
from replaydeck.hashing import outcome_hash, request_hash
from replaydeck.providers import Provider
from replaydeck.redact import Redactor
from replaydeck.schema import (
    CallKind,
    CallRecord,
    Derivation,
    ErrorInfo,
    ErrorOutcome,
    HttpOutcome,
    LLMSummary,
    Outcome,
    Run,
    RunManifest,
    RunStatus,
    StreamOutcome,
    ToolOutcome,
    Usage,
)
from replaydeck.session import activating, timestamp
from replaydeck.store import DEFAULT_ROOT, RunStore, RunWriter, with_totals


@dataclass
class PendingCall:
    """A call that has started but not finished."""

    seq: int
    kind: CallKind
    name: str
    request: dict[str, Any]
    provider: Provider | None
    known_secrets: int
    started_at: str = field(default_factory=timestamp)
    started: float = field(default_factory=time.perf_counter)


class Recorder:
    """Numbers, redacts and stores calls. Everything it keeps has already been redacted."""

    def __init__(
        self,
        name: str,
        redactor: Redactor,
        metadata: Mapping[str, str],
        *,
        store: RunStore,
        overwrite: bool = False,
        derived_from: Derivation | None = None,
    ) -> None:
        self.redactor = redactor
        self._derived_from = derived_from
        self._metadata: dict[str, str] = redactor.value(dict(metadata))
        self._lock = threading.Lock()
        self._started = 0
        self._calls: dict[int, CallRecord] = {}
        self._open_streams: dict[int, Callable[[], None]] = {}
        self._failure: ReplaydeckError | None = None
        self._cut: int | None = None
        self._closed = False
        self._known_secrets = redactor.known_secret_count
        self._name = name
        self._created_at = timestamp()
        self._writer = RunWriter(store, self._manifest("partial"), overwrite=overwrite)

    def answer(self, kind: CallKind, name: str, request: dict[str, Any]) -> CallRecord | None:
        """Return a recorded answer to use instead of a live call. A plain recording has none."""
        return None

    def begin(
        self,
        kind: CallKind,
        name: str,
        request: dict[str, Any],
        provider: Provider | None = None,
    ) -> PendingCall:
        """Reserve the next position. Calls are numbered in the order they start."""
        with self._lock:
            self._remove_new_secrets()
            seq = self._started
            self._started += 1
            return PendingCall(
                seq, kind, name, self.redactor.value(request), provider, self._known_secrets
            )

    def finish(self, call: PendingCall, outcome: Outcome) -> None:
        """Store what the call produced, on disk, before the program continues."""
        duration_ms = round((time.perf_counter() - call.started) * 1000)
        with self._lock:
            self._open_streams.pop(call.seq, None)
            if self._closed or (self._cut is not None and call.seq >= self._cut):
                return
            self._remove_new_secrets()
            request = call.request
            if call.known_secrets != self._known_secrets:
                request = self.redactor.value(request)  # a secret was learned during the call
            outcome = redact_outcome(self.redactor, outcome)
            record = CallRecord(
                seq=call.seq,
                kind=call.kind,
                name=call.name,
                request=request,
                request_hash=request_hash(call.name, request),
                outcome=outcome,
                outcome_hash=outcome_hash(outcome),
                summary=call.provider.summarize(outcome) if call.provider else None,
                started_at=call.started_at,
                duration_ms=duration_ms,
            )
            self._keep(record)

    def track_stream(self, call: PendingCall, close: Callable[[], None]) -> None:
        """Remember an open stream, in case the program never closes it."""
        self._open_streams[call.seq] = close

    def fail(self, error: ReplaydeckError) -> None:
        """Remember why this run cannot be completed, even if the program hides the exception.

        Calls that start later are not kept: something before them is missing from the run.
        """
        if self._failure is None:
            self._failure = error
            self._cut = self._started

    def complete(self) -> None:
        """Finish a run that ended normally, or explain why it is not complete."""
        self._close_streams()
        if self._failure:
            raise self._failure
        if len(self._calls) != self._started:
            missing = min(set(range(self._started)) - set(self._calls))
            raise RecordingError(f"call #{missing} was cancelled before it finished")
        self._save("complete")

    def stop(self, error: BaseException) -> None:
        """Keep the finished calls of a run that did not end normally, and say where they are."""
        with suppress(Exception):  # the program's own error matters more than an odd stream
            self._close_streams()
        with suppress(OSError):  # what was written during the run is still there
            self._save("partial", describe_error(self._failure or error))
        self._closed = True
        self._writer.close()
        error.add_note(
            f"replaydeck: kept {len(self._calls)} completed call(s) as partial run "
            f"{self._writer.name!r} in {self._writer.folder}"
        )

    def _close_streams(self) -> None:
        for close in list(self._open_streams.values()):
            close()

    def _save(self, status: RunStatus, stopped_by: ErrorInfo | None = None) -> None:
        with self._lock:
            self._remove_new_secrets()
            calls = _number_attempts([self._calls[seq] for seq in sorted(self._calls)])
            manifest = with_totals(self._manifest(status, stopped_by), calls)
            self._writer.finish(Run(manifest=manifest, calls=calls))
            self._closed = True

    def _manifest(self, status: RunStatus, stopped_by: ErrorInfo | None = None) -> RunManifest:
        """A manifest without the totals, which depend on the calls."""
        return RunManifest(
            run=self._name,
            status=status,
            stopped_by=_redact_error(self.redactor, stopped_by) if stopped_by else None,
            derived_from=self._derived_from,
            created_at=self._created_at,
            replaydeck_version=__version__,
            models=[],
            call_count=0,
            usage=Usage(),
            metadata=self._metadata,
            redactions=dict(sorted(self.redactor.counts.items())),
            redaction_fingerprint=self.redactor.fingerprint,
            content_hash=None,
        )

    def _keep(self, record: CallRecord) -> None:
        self._calls[record.seq] = record
        self._write(lambda: self._writer.append(record))

    def _write(self, action: Callable[[], None]) -> None:
        """Write to disk. A full disk must not break the program, only the recording."""
        try:
            action()
        except OSError as error:
            self.fail(RecordingError(f"could not write the recording: {error}"))

    def _remove_new_secrets(self) -> None:
        """Clean everything on disk again if a new secret, such as an API key, was learned."""
        if self.redactor.known_secret_count == self._known_secrets:
            return
        self._known_secrets = self.redactor.known_secret_count
        self._calls = {seq: self._clean_again(call) for seq, call in self._calls.items()}
        self._metadata = self.redactor.value(self._metadata)
        self._write(lambda: self._writer.rewrite(list(self._calls.values()), self._metadata))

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

    Each call is on disk as soon as it finishes. If the block raises, what was recorded so far is
    kept as a *partial* run. A complete run with the same name is replaced only with ``overwrite``,
    and only once the new one is complete. Also works as a decorator on a normal function.
    """
    redactor = with_environment_secrets(redactor)

    def start() -> Recorder:
        store = RunStore(root)
        return Recorder(name, redactor, metadata or {}, store=store, overwrite=overwrite)

    with recording(start) as recorder:
        yield recorder


@contextmanager
def recording[R: Recorder](start: Callable[[], R]) -> Iterator[R]:
    """Run one recording session. The recorder is created only when no other session is active."""
    with activating() as activate:
        recorder = start()
        activate(recorder)
        try:
            yield recorder
            recorder.complete()
        except BaseException as error:
            recorder.stop(error)
            raise


def with_environment_secrets(redactor: Redactor | None) -> Redactor:
    """The given redactor, or a new one, that also knows the secrets in the environment."""
    redactor = redactor or Redactor()
    redactor.add_environment_secrets()
    return redactor


def expect_recorder(session: object) -> Recorder:
    """Only a recorder can leave a call unanswered; a replay answers or raises."""
    if not isinstance(session, Recorder):
        raise AssertionError("a replay must answer every call")
    return session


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


def describe_error(error: BaseException) -> ErrorInfo:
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
