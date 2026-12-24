"""The hook for tools: a decorator that records results and serves them on replay."""

import builtins
import functools
import inspect
import math
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from typing import Any, overload

from replaydeck.errors import RecordedToolError, RecordingError
from replaydeck.hashing import to_json
from replaydeck.providers.base import parse_json
from replaydeck.record import Recorder, describe_error, expect_recorder
from replaydeck.replay import Replayer
from replaydeck.schema import ErrorInfo, ErrorOutcome, Outcome, ToolOutcome
from replaydeck.session import current_session, inside_tool


@overload
def tool[F: Callable[..., Any]](function: F) -> F: ...
@overload
def tool[F: Callable[..., Any]](*, name: str | None = None) -> Callable[[F], F]: ...
def tool(function: Any = None, *, name: str | None = None) -> Any:
    """Record a function's result, and return that result on replay without running it.

    Use it on anything that touches the outside world. Arguments and results must be plain JSON
    data. Without an active session the function behaves normally.
    """
    if function is None:
        return functools.partial(tool, name=name)
    if inspect.isgeneratorfunction(function) or inspect.isasyncgenfunction(function):
        raise TypeError(f"{function.__qualname__} is a generator; return a complete value instead")
    tool_name = name or function.__name__
    signature = inspect.signature(function)

    @functools.wraps(function)
    def run(*args: Any, **kwargs: Any) -> Any:
        call = _start(tool_name, signature, args, kwargs)
        if call is None:
            return function(*args, **kwargs)
        if not call.live:
            return call.recorded_result()
        with call.observe():
            return call.check_result(function(*args, **kwargs))

    @functools.wraps(function)
    async def run_async(*args: Any, **kwargs: Any) -> Any:
        call = _start(tool_name, signature, args, kwargs)
        if call is None:
            return await function(*args, **kwargs)
        if not call.live:
            return call.recorded_result()
        with call.observe():
            return call.check_result(await function(*args, **kwargs))

    return run_async if inspect.iscoroutinefunction(function) else run


class _ToolCall:
    """One call to a tool during a session."""

    def __init__(self, session: Recorder | Replayer, name: str, request: dict[str, Any]) -> None:
        self._session = session
        self._name = name
        self._recorded: Outcome | None = None
        self._result: Any = None
        self.live = True
        record = session.answer("tool", name, request)
        if record is None:
            recorder = expect_recorder(session)
            pending = recorder.begin("tool", name, request)
            self._finish: Callable[[Outcome], None] = functools.partial(recorder.finish, pending)
            return
        self._recorded = record.outcome
        self.live = isinstance(session, Replayer) and session.live_tools
        if isinstance(session, Replayer):
            self._finish = functools.partial(session.check_live_outcome, record)

    def recorded_result(self) -> Any:
        """Return a fresh copy of the recorded value, or raise the recorded error."""
        if isinstance(self._recorded, ErrorOutcome):
            raise _recreate_error(self._recorded.error)
        if isinstance(self._recorded, ToolOutcome):
            return parse_json(to_json(self._recorded.value))[1]
        raise AssertionError("a tool call cannot have an HTTP response")

    @contextmanager
    def observe(self) -> Iterator[None]:
        """Run the real tool and note its result or its exception."""
        with inside_tool():
            try:
                yield
            except RecordingError:
                raise
            except Exception as error:
                self._finish(ErrorOutcome(error=describe_error(error)))
                raise
        self._finish(ToolOutcome(value=self._result))

    def check_result(self, value: Any) -> Any:
        """Make sure replay will be able to return exactly the same value."""
        _require_json(self._session, value, f"the result of tool {self._name!r}")
        self._result = value
        return value


def _start(
    name: str, signature: inspect.Signature, args: tuple[Any, ...], kwargs: dict[str, Any]
) -> _ToolCall | None:
    """Begin a tool call, or return ``None`` when nothing is being recorded or replayed."""
    session = current_session()
    if session is None:
        return None
    bound = signature.bind(*args, **kwargs)
    bound.apply_defaults()
    arguments = {
        key: list(value)
        if signature.parameters[key].kind is inspect.Parameter.VAR_POSITIONAL
        else value
        for key, value in bound.arguments.items()
    }
    return _begin(session, name, arguments)


def _begin(session: Recorder | Replayer, name: str, arguments: dict[str, Any]) -> _ToolCall:
    for key, value in arguments.items():
        _require_json(session, value, f"argument {key!r} of tool {name!r}")
    return _ToolCall(session, name, {"arguments": arguments})


async def run_dynamic_tool(
    name: str, arguments: dict[str, Any], function: Callable[[], Awaitable[Any]]
) -> Any:
    """Record or replay a tool that is only known by its name, such as one from an MCP server."""
    session = current_session()
    if session is None:
        return await function()
    call = _begin(session, name, arguments)
    if not call.live:
        return call.recorded_result()
    with call.observe():
        return call.check_result(await function())


def _recreate_error(error: ErrorInfo) -> Exception:
    """Recreate built-in exceptions by name. Nothing is ever imported because a file says so."""
    kind = getattr(builtins, error.error_type, None) if error.builtin else None
    if isinstance(kind, type) and issubclass(kind, Exception):
        try:
            return kind(error.message)
        except TypeError:  # a few, such as UnicodeDecodeError, need more than a message
            pass
    return RecordedToolError(error.error_type, error.message)


def _require_json(session: Recorder | Replayer, value: Any, description: str) -> None:
    problem = _find_non_json(value)
    if problem:
        error = RecordingError(
            f"{description} must be plain JSON data (dict, list, str, int, float, bool or None), "
            f"but it contains {problem}"
        )
        session.fail(error)
        raise error


def _find_non_json(value: Any) -> str | None:
    """Name the first part that would change on its way through JSON, such as a tuple."""
    if value is None or type(value) in (str, int, bool):
        return None
    if type(value) is float:
        return None if math.isfinite(value) else f"the number {value}"
    if type(value) is list:
        return next((problem for item in value if (problem := _find_non_json(item))), None)
    if type(value) is dict:
        if any(type(key) is not str for key in value):
            return "a dict key that is not a string"
        return _find_non_json(list(value.values()))
    return f"a value of type {type(value).__name__}"
