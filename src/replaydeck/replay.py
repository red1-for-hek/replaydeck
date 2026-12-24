"""Replay a run without a model. See docs/adr/ADR-002-determinism-contract.md."""

import threading
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import Any, Literal

from replaydeck.errors import DriftError, PartialRunError, ReplaydeckError, UnsafeReplayWarning
from replaydeck.hashing import outcome_hash, request_hash
from replaydeck.jsondiff import differences, excerpt
from replaydeck.record import redact_outcome, with_environment_secrets
from replaydeck.redact import Redactor
from replaydeck.schema import CallKind, CallRecord, Outcome, Run, describe_origin
from replaydeck.session import activating
from replaydeck.store import DEFAULT_ROOT, RunStore

ReplayMode = Literal["strict", "fuzzy"]
DriftReason = Literal[
    "changed_request",
    "unexpected_call",
    "unused_calls",
    "live_result_changed",
    "partial_recording",
]
_MAX_DIFFERENCES = 5


@dataclass(frozen=True)
class Drift:
    """One way in which the program no longer matches the recording."""

    seq: int
    reason: DriftReason
    message: str


class Replayer:
    """Hands out recorded calls in order and checks that the program still makes them."""

    def __init__(
        self, run: Run, redactor: Redactor, mode: ReplayMode = "strict", live_tools: bool = False
    ) -> None:
        self.run = run
        self.redactor = redactor
        self.mode = mode
        self.live_tools = live_tools
        self.drifts: list[Drift] = []
        self._lock = threading.Lock()
        self._position = 0
        self._failure: ReplaydeckError | None = None

    @property
    def failure(self) -> ReplaydeckError | None:
        """The error that ended this replay, if any."""
        return self._failure

    def answer(self, kind: CallKind, name: str, request: dict[str, Any]) -> CallRecord:
        """Match a live call with the next recorded one."""
        with self._lock:
            if self._failure:
                raise self._failure
            request = self.redactor.value(request)
            if self._position >= len(self.run.calls):
                if self.run.partial:
                    self._report_partial(f"there is no recorded answer for {name!r}", fatal=True)
                message = f"unexpected extra call to {name!r}; the recording has already ended"
                self._report("unexpected_call", message, fatal=True)
            recorded = self.run.calls[self._position]
            if (recorded.kind, recorded.name) != (kind, name):
                message = f"expected a call to {recorded.name!r}, but the program called {name!r}"
                self._report("unexpected_call", message, fatal=True)
            if recorded.request_hash != request_hash(name, request):
                changes = describe_changes(recorded.request, request)
                self._report("changed_request", f"the request to {name!r} changed:\n{changes}")
            self._position += 1
            return recorded

    def check_live_outcome(self, recorded: CallRecord, outcome: Outcome) -> None:
        """Compare what a tool really returned with what was recorded."""
        outcome = redact_outcome(self.redactor, outcome)
        if outcome_hash(outcome) != recorded.outcome_hash:
            changes = describe_changes(recorded.outcome.model_dump(), outcome.model_dump())
            message = f"the live result of {recorded.name!r} changed:\n{changes}"
            with self._lock:
                self._report("live_result_changed", message, seq=recorded.seq)

    def fail(self, error: ReplaydeckError) -> None:
        """End the replay. Later calls, and the end of the session, raise the same error."""
        self._failure = self._failure or error

    def finish(self) -> None:
        """Check at the end that the program used the whole recording."""
        if self._failure:
            raise self._failure
        unused = len(self.run.calls) - self._position
        if unused:
            name = self.run.calls[self._position].name
            self._report(
                "unused_calls",
                f"the program stopped early: {unused} recorded call(s) were not made, "
                f"starting with {name!r}",
            )
        elif self.run.partial:
            self._report_partial("the rest of the program was not checked")

    def explain(self, error: BaseException) -> None:
        """Add a note to the program's own error if the recording ended at the same place."""
        if self.run.partial and self._position == len(self.run.calls):
            error.add_note(f"replaydeck: {self.describe_partial()}")

    def describe_partial(self) -> str:
        """Say how far a partial recording goes."""
        return (
            f"run {self.run.manifest.run!r} is PARTIAL: recording stopped after "
            f"{len(self.run.calls)} completed call(s) ({self.run.stop_reason})"
        )

    def _report_partial(self, consequence: str, *, fatal: bool = False) -> None:
        message = f"{self.describe_partial()}; {consequence}"
        self.drifts.append(Drift(self._position, "partial_recording", message))
        if fatal or self.mode == "strict":
            self._failure = PartialRunError(message)
            raise self._failure

    def _report(
        self,
        reason: DriftReason,
        message: str,
        *,
        fatal: bool = False,
        seq: int | None = None,
    ) -> None:
        """Note a drift, and raise it unless fuzzy mode can carry on."""
        seq = self._position if seq is None else seq
        self.drifts.append(Drift(seq, reason, message))
        if fatal or self.mode == "strict":
            hint = ""
            if self.redactor.fingerprint != self.run.manifest.redaction_fingerprint:
                hint = "\n(The redaction rules changed since this run was recorded.)"
            if origin := describe_origin(self.run.manifest):
                hint += f"\n(This run is not a plain recording: {origin}. See `replaydeck fork`.)"
            run_name = self.run.manifest.run
            self._failure = DriftError(f"run {run_name!r}, call #{seq}: {message}{hint}")
            raise self._failure


@contextmanager
def replay(
    name: str,
    *,
    root: str | Path = DEFAULT_ROOT,
    mode: ReplayMode = "strict",
    live_tools: bool = False,
    redactor: Redactor | None = None,
) -> Iterator[Replayer]:
    """Serve recorded answers to every model and tool call made inside the ``with`` block.

    ``mode="fuzzy"`` collects changed requests in ``.drifts`` instead of raising.
    A partial run replays the calls it has and then raises ``PartialRunError``.
    ``live_tools=True`` is UNSAFE: tools run for real and may repeat their side effects.
    """
    if mode not in ("strict", "fuzzy"):
        raise ValueError(f"mode must be 'strict' or 'fuzzy', not {mode!r}")
    run = RunStore(root).load(name)
    if live_tools:
        warnings.warn(
            "live_tools=True runs tools for real, repeating any side effects they have",
            UnsafeReplayWarning,
            stacklevel=3,
        )
    replayer = Replayer(run, with_environment_secrets(redactor), mode, live_tools)
    with activating() as activate:
        activate(replayer)
        try:
            yield replayer
        except (KeyboardInterrupt, GeneratorExit):
            raise
        except BaseException as error:
            # The program may have caught the drift and failed in some other way because of it.
            if replayer.failure and error is not replayer.failure:
                raise replayer.failure from error
            replayer.explain(error)
            raise
        replayer.finish()


def describe_changes(recorded: Any, live: Any) -> str:
    """List the first few differences, one per line."""
    found = list(islice(differences(recorded, live), _MAX_DIFFERENCES + 1))
    lines = []
    for path, before, after in found[:_MAX_DIFFERENCES]:
        left, right = excerpt(before, after)
        lines.append(f"  {path}\n    recorded: {left}\n    now:      {right}")
    if len(found) > _MAX_DIFFERENCES:
        lines.append("  ... and more")
    return "\n".join(lines)
