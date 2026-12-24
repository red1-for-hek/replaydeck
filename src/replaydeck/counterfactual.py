"""Ask "what if?": edit a recorded tool result, or continue a recorded run live.

See ADR-003. Every run made here names its source, so it cannot pass for a plain recording.
"""

import warnings
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal

from replaydeck import __version__
from replaydeck.diff import comparable_input
from replaydeck.errors import DriftError, RecordingError, ReplaydeckError, UnsafeReplayWarning
from replaydeck.hashing import outcome_hash, request_hash
from replaydeck.record import Recorder, recording, redact_outcome, with_environment_secrets
from replaydeck.redact import Redactor
from replaydeck.replay import describe_changes
from replaydeck.schema import (
    CallKind,
    CallRecord,
    Derivation,
    Edit,
    ErrorInfo,
    ErrorOutcome,
    Run,
    ToolOutcome,
)
from replaydeck.session import timestamp
from replaydeck.store import DEFAULT_ROOT, RunStore, with_totals


def edit_run(
    source: Run,
    name: str,
    outcomes: Mapping[int, ToolOutcome | ErrorOutcome],
    *,
    canary: str | None = None,
    redactor: Redactor | None = None,
) -> Run:
    """Copy a run and replace the results of some of its tool calls."""
    if not outcomes:
        raise ReplaydeckError("nothing to edit")
    redactor = with_environment_secrets(redactor)
    calls = list(source.calls)
    derived = source.manifest.derived_from
    edits = list(derived.edits) if derived else []
    for seq, outcome in sorted(outcomes.items()):
        call = find_tool_call(source, seq)
        cleaned = redact_outcome(redactor, outcome)
        calls[seq] = call.model_copy(
            update={"outcome": cleaned, "outcome_hash": outcome_hash(cleaned)}
        )
        kind: Literal["result", "error"] = "error" if call_failed(cleaned) else "result"
        edits.append(Edit(seq=seq, tool=call.name, kind="canary" if canary else kind))
    manifest = source.manifest.model_copy(
        update={
            "run": name,
            "created_at": timestamp(),
            "replaydeck_version": __version__,
            "schema_version": type(source.manifest).model_fields["schema_version"].default,
            "derived_from": Derivation(
                source=source.manifest.run,
                source_hash=source.manifest.content_hash,
                edits=edits,
                forked_at=derived.forked_at if derived else None,
                canary=canary or (derived.canary if derived else None),
            ),
        }
    )
    return Run(manifest=with_totals(manifest, calls), calls=calls)


def call_failed(outcome: object) -> bool:
    return isinstance(outcome, ErrorOutcome)


def error_outcome(message: str) -> ErrorOutcome:
    """A made-up tool failure. ``RuntimeError`` is used because its class is always available."""
    return ErrorOutcome(error=ErrorInfo(error_type="RuntimeError", message=message, builtin=True))


def find_tool_call(run: Run, seq: int) -> CallRecord:
    """Return a tool call by its number, with a helpful message if it is not one."""
    tools = [call for call in run.calls if call.kind == "tool"]
    for call in tools:
        if call.seq == seq:
            return call
    known = ", ".join(f"#{call.seq} {call.name}" for call in tools) or "none"
    raise ReplaydeckError(
        f"call #{seq} of {run.manifest.run!r} is not a tool call (tools: {known})"
    )


class Forker(Recorder):
    """Answers the first calls from another run and then records live ones."""

    def __init__(
        self,
        name: str,
        redactor: Redactor,
        source: Run,
        at: int,
        *,
        live_tools: bool,
        **options: Any,
    ) -> None:
        derived = source.manifest.derived_from
        super().__init__(
            name,
            redactor,
            derived_from=Derivation(
                source=source.manifest.run,
                source_hash=source.manifest.content_hash,
                # All of them: an edited tool result can also be used after the fork.
                edits=derived.edits if derived else [],
                forked_at=at,
                canary=derived.canary if derived else None,
            ),
            **options,
        )
        self._source = source
        self._at = at
        self._live_tools = live_tools
        self._unused_tools = [call for call in source.calls[at:] if call.kind == "tool"]

    def answer(self, kind: CallKind, name: str, request: dict[str, Any]) -> CallRecord | None:
        """Answer from the source before the fork, and tools also after it."""
        with self._lock:
            if self._failure:
                raise self._failure
            self._remove_new_secrets()
            request = self.redactor.value(request)
            if self._started < self._at:
                recorded = self._source.calls[self._started]
                self._check_same_input(recorded, kind, name, request)
            elif kind == "tool" and not self._live_tools:
                recorded = self._take_tool_result(name, request)
            else:
                return None
            # The new request is kept, so that replaying the fork sees what this program sends.
            record = recorded.model_copy(
                update={
                    "seq": self._started,
                    "request": request,
                    "request_hash": request_hash(name, request),
                    "attempt": 1,
                }
            )
            self._started += 1
            self._keep(record)
            return record

    def complete(self) -> None:
        if self._failure is None and self._started < self._at:
            self.fail(
                DriftError(
                    f"the program made only {self._started} of the {self._at} recorded call(s) "
                    "before the fork"
                )
            )
        super().complete()

    def _check_same_input(
        self, recorded: CallRecord, kind: CallKind, name: str, request: dict[str, Any]
    ) -> None:
        if recorded.kind != kind or (kind == "tool" and recorded.name != name):
            self._stop_fork(
                f"expected a call to {recorded.name!r}, but the program called {name!r}"
            )
        before = comparable_input(kind, recorded.request)
        now = comparable_input(kind, request)
        if before != now:
            self._stop_fork(f"the input changed:\n{describe_changes(before, now)}")

    def _stop_fork(self, message: str) -> None:
        error = DriftError(
            f"cannot fork {self._source.manifest.run!r}: at call #{self._started}, before the "
            f"fork, {message}"
        )
        self.fail(error)
        raise error

    def _take_tool_result(self, name: str, request: dict[str, Any]) -> CallRecord:
        """Use a recorded result once. The same tool with other arguments has no known result."""
        wanted = request_hash(name, request)
        for index, call in enumerate(self._unused_tools):
            if call.request_hash == wanted:
                return self._unused_tools.pop(index)
        error = RecordingError(
            f"tool {name!r} has no unused recorded result for these arguments, so the fork "
            "stopped at this call. Allow live tools to run it for real (this repeats its side "
            "effects)"
        )
        self.fail(error)
        raise error


@contextmanager
def fork(
    source: str,
    name: str,
    *,
    at: int | None = None,
    live_tools: bool = False,
    root: str | Path = DEFAULT_ROOT,
    overwrite: bool = False,
    metadata: Mapping[str, str] | None = None,
    redactor: Redactor | None = None,
) -> Iterator[Forker]:
    """Repeat a run up to call ``at`` and let real models continue from there.

    Tools are still answered from the recording. ``live_tools=True`` is UNSAFE: tools after the
    fork then run for real. Without ``at``, a simulation is continued right after its last edit,
    and a partial run where it stopped, trying again the calls that failed at its end.
    """
    store = RunStore(root)
    run = store.load(source)
    if source == name:
        raise ReplaydeckError("a fork needs a name of its own")
    if at is None:
        at = _default_fork_point(run)
    if not 0 <= at <= len(run.calls):
        raise ReplaydeckError(f"cannot fork at {at}: {source!r} has {len(run.calls)} call(s)")
    if live_tools:
        warnings.warn(
            "live_tools=True runs tools for real after the fork", UnsafeReplayWarning, stacklevel=3
        )
    cleaner = with_environment_secrets(redactor)

    def start() -> Forker:
        return Forker(
            name,
            cleaner,
            run,
            at,
            live_tools=live_tools,
            metadata=metadata or {},
            store=store,
            overwrite=overwrite,
        )

    with recording(start) as forker:
        yield forker


def _default_fork_point(run: Run) -> int:
    derived = run.manifest.derived_from
    if derived and derived.edits and derived.forked_at is None:
        return max(edit.seq for edit in derived.edits) + 1
    if run.partial:
        return _length_without_final_failures(run)
    raise ReplaydeckError(
        f"say at which call to fork: {run.manifest.run!r} is neither a simulation nor partial"
    )


def _length_without_final_failures(run: Run) -> int:
    length = len(run.calls)
    while length and run.calls[length - 1].failed:
        length -= 1
    return length
