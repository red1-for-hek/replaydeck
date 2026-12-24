import asyncio
import contextlib

import pytest

import replaydeck
from replaydeck.store import RunStore


class Counter:
    """Counts how often a tool really runs."""

    def __init__(self):
        self.runs = 0


@pytest.fixture
def counter():
    return Counter()


def test_a_tool_does_not_run_on_replay(counter):
    @replaydeck.tool
    def send_email(to, *, subject="Hello"):
        counter.runs += 1
        return {"sent": True, "to": to}

    with replaydeck.record("demo"):
        recorded = send_email("team")
    with replaydeck.replay("demo"):
        assert send_email("team") == recorded
        assert counter.runs == 1
    call = RunStore().load("demo").calls[0]
    assert call.request == {"arguments": {"to": "team", "subject": "Hello"}}


def test_changing_a_replayed_result_does_not_affect_the_recording():
    @replaydeck.tool
    def items():
        return ["a"]

    with replaydeck.record("demo"):
        items()
    with replaydeck.replay("demo") as session:
        items().append("b")
        assert session.run.calls[0].outcome.value == ["a"]


def test_changed_arguments_and_wrong_tools_are_drift():
    @replaydeck.tool
    def search(query):
        return query

    @replaydeck.tool(name="delete")
    def remove(query):
        return query

    with replaydeck.record("demo"):
        search("a")
    with pytest.raises(replaydeck.DriftError, match=r"arguments\.query"), replaydeck.replay("demo"):
        search("b")
    with (
        pytest.raises(replaydeck.DriftError, match=r"expected a call to 'search'.*'delete'"),
        replaydeck.replay("demo", mode="fuzzy"),
    ):
        remove("a")


class CustomError(Exception):
    pass


@pytest.mark.parametrize(
    ("error", "expected", "message"),
    [
        (ValueError("bad city"), ValueError, "bad city"),
        (KeyError("name"), KeyError, "'name'"),
        (FileNotFoundError(2, "No such file"), FileNotFoundError, "[Errno 2] No such file"),
        (CustomError("custom"), replaydeck.RecordedToolError, "CustomError: custom"),
        (
            UnicodeDecodeError("utf-8", b"x", 0, 1, "bad byte"),
            replaydeck.RecordedToolError,
            "UnicodeDecodeError: 'utf-8' codec can't decode byte 0x78 in position 0: bad byte",
        ),
    ],
)
def test_tool_errors_are_raised_again(error, expected, message):
    @replaydeck.tool
    def fail():
        raise error

    with replaydeck.record("demo"), pytest.raises(type(error)):
        fail()
    with replaydeck.replay("demo"), pytest.raises(expected) as caught:
        fail()
    assert str(caught.value) == message


def test_async_tools(counter):
    @replaydeck.tool
    async def fetch(url):
        counter.runs += 1
        return url.upper()

    with replaydeck.record("demo"):
        assert asyncio.run(fetch("a")) == "A"
    with replaydeck.replay("demo"):
        assert asyncio.run(fetch("a")) == "A"
    assert counter.runs == 1


@pytest.mark.parametrize("value", [(1, 2), {1: "a"}, {"a": {1}}, [object()], float("nan"), b"x"])
def test_results_that_would_change_on_replay_are_refused(value):
    @replaydeck.tool
    def odd():
        return value

    with pytest.raises(replaydeck.RecordingError, match="plain JSON"), replaydeck.record("demo"):
        with contextlib.suppress(Exception):  # hiding the error must not help
            odd()
    assert RunStore().load("demo").partial


def test_arguments_must_be_json_too(counter):
    @replaydeck.tool
    def save(value):
        counter.runs += 1

    with (
        pytest.raises(replaydeck.RecordingError, match="argument 'value' of tool 'save'"),
        replaydeck.record("demo"),
    ):
        save(object())
    assert counter.runs == 0


def test_a_tool_inside_a_tool_belongs_to_the_outer_tool(counter):
    @replaydeck.tool
    def inner():
        counter.runs += 1
        return 1

    @replaydeck.tool
    def outer(*values):
        return inner() + sum(values)

    with replaydeck.record("demo"):
        assert outer(2, 3) == 6
    with replaydeck.replay("demo"):
        assert outer(2, 3) == 6
    assert counter.runs == 1
    assert [call.name for call in RunStore().load("demo").calls] == ["outer"]


def test_live_tools_run_for_real_and_report_changes(counter):
    @replaydeck.tool
    def tick():
        counter.runs += 1
        return counter.runs

    with replaydeck.record("demo"):
        tick()
    with (
        pytest.warns(replaydeck.UnsafeReplayWarning, match="side effects"),
        replaydeck.replay("demo", live_tools=True, mode="fuzzy") as session,
    ):
        assert tick() == 2
    assert [drift.reason for drift in session.drifts] == ["live_result_changed"]
    with (
        pytest.warns(replaydeck.UnsafeReplayWarning),
        pytest.raises(replaydeck.DriftError, match="live result of 'tick' changed"),
        replaydeck.replay("demo", live_tools=True),
    ):
        tick()


def test_without_a_session_a_tool_is_an_ordinary_function():
    @replaydeck.tool
    def pair(a, b):
        """Return a pair."""
        return (a, b)

    assert pair(1, b=2) == (1, 2)
    assert (pair.__name__, pair.__doc__) == ("pair", "Return a pair.")


def test_generators_are_refused_early():
    with pytest.raises(TypeError, match="generator"):

        @replaydeck.tool
        def numbers():
            yield 1
