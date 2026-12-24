"""Keeps track of the one recording or replay that is active in this process."""

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from replaydeck.errors import ReplaydeckError

if TYPE_CHECKING:
    from replaydeck.record import Recorder
    from replaydeck.replay import Replayer

    Session = Recorder | Replayer

_lock = threading.Lock()
_active: "Session | None" = None
_reserved = False

# True while a recorded tool is running. Whatever the tool does belongs to the tool's own
# record, so calls made inside it are not recorded a second time.
_inside_tool: ContextVar[bool] = ContextVar("replaydeck_inside_tool", default=False)


def current_session() -> "Session | None":
    """The session that should see the current call, if any.

    The session is shared by all threads on purpose: a worker thread must not be able to make a
    live call during replay just because it was started separately.
    """
    return None if _inside_tool.get() else _active


@contextmanager
def activating() -> Iterator["Callable[[Session], None]"]:
    """Reserve the process for one session, and give back a function that makes it active.

    Reserving comes first so that a second session is refused before it creates any files. Sessions
    cannot be nested because the order of calls would be unclear.
    """
    global _active, _reserved
    with _lock:
        if _reserved:
            raise ReplaydeckError("a replaydeck session is already active in this process")
        _reserved = True

    def activate(session: "Session") -> None:
        global _active
        _active = session

    try:
        yield activate
    finally:
        with _lock:
            _active = None
            _reserved = False


@contextmanager
def inside_tool() -> Iterator[None]:
    """Mark that a recorded tool is running."""
    token = _inside_tool.set(True)
    try:
        yield
    finally:
        _inside_tool.reset(token)


def timestamp() -> str:
    """Current UTC time, such as ``2026-01-31T12:00:00.000Z``."""
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
