"""Crash safety. See "Crash safety / partial tapes" in ADR-002."""

import asyncio
import json
import subprocess
import sys
import textwrap

import httpx
import pytest

import replaydeck
from replaydeck.cli import main
from replaydeck.diff import diff_runs, render_text
from replaydeck.errors import IntegrityError, PartialRunError
from replaydeck.store import RunStore
from tests.fake_api import FakeServer, chunk, completion, sse_response

URL = "http://model.test/v1/chat/completions"
PLAIN_KEY = "a-key-without-any-known-format"


@replaydeck.tool
def step(number):
    return f"result {number}"


def program(steps, crash=False):
    for number in range(steps):
        step(number)
    if crash:
        raise ZeroDivisionError("the agent crashed")


def record_crash(name="demo", steps=2, **options):
    with (
        pytest.raises(ZeroDivisionError) as caught,
        replaydeck.record(name, **options),
    ):
        program(steps, crash=True)
    return caught.value


def read_manifest(name="demo"):
    return json.loads((RunStore().path(name) / "manifest.json").read_text("utf-8"))


def test_a_run_that_raises_leaves_a_readable_partial_tape():
    error = record_crash()
    run = RunStore().load("demo")
    assert run.partial
    assert [call.outcome.value for call in run.calls] == ["result 0", "result 1"]
    assert run.stop_reason == "ZeroDivisionError: the agent crashed"
    manifest = read_manifest()
    assert manifest["status"] == "partial"
    assert manifest["call_count"] == 2
    assert "kept 2 completed call(s) as partial run 'demo'" in error.__notes__[0]


def test_a_clean_run_has_a_finalized_manifest():
    with replaydeck.record("demo"):
        program(2)
    manifest = read_manifest()
    assert manifest["status"] == "complete"
    assert manifest["stopped_by"] is None
    assert manifest["call_count"] == 2
    assert manifest["content_hash"].startswith("sha256:")
    names = sorted(path.name for path in RunStore().path("demo").iterdir())
    assert names == ["calls.jsonl", "manifest.json"]


def test_every_call_is_on_disk_before_the_program_continues():
    with replaydeck.record("demo"):
        for number in range(3):
            step(number)
            run = RunStore().load("demo")
            assert run.partial
            assert len(run.calls) == number + 1
            assert read_manifest()["call_count"] == number + 1


@pytest.mark.parametrize("ending", ["os._exit(7)", "os.kill(os.getpid(), signal.SIGKILL)"])
def test_a_killed_process_leaves_its_finished_calls(tmp_path, ending):
    """No cleanup code runs here at all, which is what a real crash looks like."""
    if "SIGKILL" in ending and sys.platform == "win32":
        pytest.skip("Windows has no SIGKILL")
    script = tmp_path / "agent.py"
    script.write_text(
        textwrap.dedent(f"""
            import os, signal
            import replaydeck

            @replaydeck.tool
            def step(number):
                if number == 2:
                    {ending}
                return f"result {{number}}"

            with replaydeck.record("demo"):
                for number in range(5):
                    step(number)
        """)
    )
    assert subprocess.run([sys.executable, str(script)], check=False).returncode != 0
    run = RunStore().load("demo")
    assert run.partial
    assert len(run.calls) == 2
    assert run.stop_reason == "the process ended abruptly"
    with pytest.raises(PartialRunError, match="after 2 completed"), replaydeck.replay("demo"):
        program(5)


def test_replaying_a_partial_tape_serves_the_prefix_and_then_reports():
    record_crash()
    results = []
    with pytest.raises(PartialRunError) as caught, replaydeck.replay("demo"):
        for number in range(3):
            results.append(step(number))
    assert results == ["result 0", "result 1"]
    message = str(caught.value)
    assert "PARTIAL" in message
    assert "after 2 completed call(s) (ZeroDivisionError: the agent crashed)" in message
    assert "no recorded answer for 'step'" in message


def test_a_program_that_fits_a_partial_tape_still_does_not_pass():
    record_crash()
    with pytest.raises(PartialRunError, match="not checked"), replaydeck.replay("demo"):
        program(2)


def test_fuzzy_replay_reports_a_partial_tape_without_raising():
    record_crash()
    with replaydeck.replay("demo", mode="fuzzy") as session:
        program(2)
    assert [drift.reason for drift in session.drifts] == ["partial_recording"]


def test_replaying_the_same_crash_shows_the_programs_own_error():
    record_crash()
    with pytest.raises(ZeroDivisionError) as caught, replaydeck.replay("demo"):
        program(2, crash=True)
    assert "PARTIAL" in caught.value.__notes__[0]


def test_ordinary_drift_in_a_partial_tape_is_still_drift():
    record_crash()
    with pytest.raises(replaydeck.DriftError, match="changed") as caught:
        with replaydeck.replay("demo"):
            step("something else")
    assert not isinstance(caught.value, PartialRunError)


def test_a_crash_never_replaces_a_complete_run():
    with replaydeck.record("demo"):
        program(1)
    before = RunStore().load("demo")
    record_crash(overwrite=True)
    assert RunStore().load("demo") == before
    assert len(RunStore().load("demo.partial").calls) == 2

    with replaydeck.record("demo", overwrite=True):
        program(3)
    assert len(RunStore().load("demo").calls) == 3
    assert RunStore().names() == ["demo"]
    assert not (RunStore().root / "tmp").exists()


def test_a_partial_run_is_only_replaced_when_asked():
    record_crash()
    with pytest.raises(replaydeck.RunExistsError, match="a partial run 'demo'"):
        with replaydeck.record("demo"):
            pass
    assert len(RunStore().load("demo").calls) == 2
    with replaydeck.record("demo", overwrite=True):
        program(1)
    assert not RunStore().load("demo").partial


def test_a_half_written_last_line_is_ignored():
    record_crash()
    calls = RunStore().path("demo") / "calls.jsonl"
    # A crash can also cut through the middle of one character.
    calls.write_bytes(calls.read_bytes() + '{"seq":2,"kind":"tool","name":"ঢ'.encode()[:-1])
    assert len(RunStore().load("demo").calls) == 2


def test_other_damage_to_a_partial_tape_is_detected():
    record_crash()
    path = RunStore().path("demo") / "calls.jsonl"
    content = path.read_text("utf-8")
    first, second = content.splitlines(keepends=True)
    for damaged, message in [
        (content.replace("result 1", "result 9"), "outcome of call #1 was changed"),
        (first, "2 call.s. were completed, but only 1"),
        (first + second + second, "appears twice"),
        (first[:-9] + "\n" + second, "unreadable"),
        (content.replace('"duration_ms":0', '"duration_ms":5'), "does not match"),
    ]:
        path.write_text(damaged, "utf-8")
        with pytest.raises(IntegrityError, match=message):
            RunStore().load("demo")


def test_calls_after_a_gap_are_kept_but_not_replayed():
    """The slow call #1 never finishes, although #2 already has."""

    @replaydeck.tool
    async def wait(seconds):
        await asyncio.sleep(seconds)
        return seconds

    async def crash_while_waiting():
        await wait(0)
        slow = asyncio.create_task(wait(60))
        await asyncio.sleep(0)
        await wait(0)
        slow.cancel()
        raise ZeroDivisionError

    with pytest.raises(ZeroDivisionError), replaydeck.record("demo"):
        asyncio.run(crash_while_waiting())
    run = RunStore().load("demo")
    assert [call.seq for call in run.calls] == [0]
    assert [call.seq for call in run.after_gap] == [2]
    assert run.manifest.call_count == 1
    assert read_manifest()["call_count"] == 2


def test_an_open_stream_is_kept_up_to_its_last_event():
    server = FakeServer(sse_response([chunk("Hel"), chunk("lo")]))
    client = replaydeck.http_client(transport=server)
    with pytest.raises(ZeroDivisionError), replaydeck.record("demo"):
        request = client.build_request("POST", URL, json={"model": "m", "messages": []})
        next(client.send(request, stream=True).iter_bytes())
        raise ZeroDivisionError
    (call,) = RunStore().load("demo").calls
    assert call.outcome.ended == "closed"


def test_nothing_is_kept_after_a_call_that_could_not_be_recorded():
    @replaydeck.tool
    def bad():
        return {1, 2}

    with pytest.raises(replaydeck.RecordingError), replaydeck.record("demo"):
        step(0)
        with pytest.raises(replaydeck.RecordingError):
            bad()
        step(1)
    run = RunStore().load("demo")
    assert len(run.calls) == 1
    assert run.after_gap == []
    assert "plain JSON" in run.stop_reason


def test_a_full_disk_stops_the_recording_but_not_the_program(monkeypatch):
    def full(*_):
        raise OSError("disk full")

    with pytest.raises(replaydeck.RecordingError, match="disk full"), replaydeck.record("demo"):
        step(0)
        monkeypatch.setattr("replaydeck.store.RunWriter.append", full)
        assert step(1) == "result 1"
        assert step(2) == "result 2"


def test_a_secret_learned_late_is_removed_from_disk_at_once(tmp_path):
    def on_disk():
        return "".join(path.read_text("utf-8") for path in tmp_path.rglob("*") if path.is_file())

    client = replaydeck.http_client(transport=FakeServer(completion()))

    @replaydeck.tool
    def read_config():
        return PLAIN_KEY

    with replaydeck.record("demo", metadata={"note": PLAIN_KEY}):
        read_config()
        assert PLAIN_KEY in on_disk()  # the window that ADR-002 warns about
        client.post(URL, json={"model": "m", "messages": []}, headers={"x-api-key": PLAIN_KEY})
        assert PLAIN_KEY not in on_disk()
        assert len(RunStore().load("demo").calls) == 2
    assert PLAIN_KEY not in on_disk()


def test_the_reason_for_stopping_is_redacted():
    secret = "sk-" + "FAKEFAKEFAKEFAKE1234567890"
    with pytest.raises(ValueError, match="FAKE"), replaydeck.record("demo"):
        raise ValueError(f"bad key {secret}")
    assert RunStore().load("demo").stop_reason == "ValueError: bad key [REDACTED:openai-key]"


def test_diff_reports_where_a_partial_tape_stops():
    with replaydeck.record("full"):
        program(4)
    record_crash("crashed", steps=2)
    full, crashed = RunStore().load("full"), RunStore().load("crashed")
    for diff in (diff_runs(full, crashed), diff_runs(crashed, full)):
        assert [step.cause for step in diff.steps] == [None, None, "truncated", "truncated"]
        assert not diff.diverged
        assert not diff.comparable
        text = render_text(diff)
        assert "PARTIAL crashed stopped after 2 completed call(s): ZeroDivisionError" in text
        assert "No divergence up to the point where recording stopped" in text


def test_a_difference_before_the_crash_is_still_found():
    with replaydeck.record("full"):
        program(3)
    with pytest.raises(ZeroDivisionError), replaydeck.record("crashed"):
        step("other")
        raise ZeroDivisionError
    diff = diff_runs(RunStore().load("full"), RunStore().load("crashed"))
    assert diff.diverged
    assert [step.cause for step in diff.steps] == ["inherited", "truncated", "truncated"]


def test_a_version_1_run_can_still_be_read():
    with replaydeck.record("demo"):
        program(2)
    path = RunStore().path("demo") / "manifest.json"
    manifest = read_manifest()
    del manifest["status"], manifest["stopped_by"]
    path.write_text(json.dumps(manifest | {"schema_version": 1}), "utf-8")
    assert not RunStore().load("demo").partial
    with replaydeck.replay("demo"):
        program(2)


def test_the_command_line_with_a_partial_run(tmp_path, capsys):
    (tmp_path / "agent.py").write_text(
        "import sys, replaydeck\n"
        "@replaydeck.tool\n"
        "def step(n): return n\n"
        "step(0)\n"
        "if '--crash' in sys.argv: raise ValueError('boom')\n"
        "step(1)\n"
    )
    assert main(["record", "crashed", "agent.py", "--crash"]) == 1
    errors = capsys.readouterr().err
    assert "ValueError: boom" in errors
    assert "kept 1 completed call(s) as partial run 'crashed'" in errors
    assert main(["record", "full", "agent.py"]) == 0

    capsys.readouterr()
    assert main(["inspect"]) == 0
    assert capsys.readouterr().out == "crashed  (partial)\nfull\n"
    assert main(["inspect", "crashed"]) == 0
    assert "PARTIAL     stopped after 1 completed call(s)" in capsys.readouterr().out

    assert main(["replay", "crashed", "agent.py"]) == 1
    errors = capsys.readouterr().err
    assert "is PARTIAL" in errors
    assert "drift:" not in errors
    assert main(["diff", "--exit-code", "full", "crashed"]) == 1
    assert "truncated" in capsys.readouterr().out


def test_a_connection_error_that_ends_the_program_is_the_last_call():
    client = replaydeck.http_client(transport=FakeServer(httpx.ConnectError("no route")))
    with pytest.raises(httpx.ConnectError), replaydeck.record("demo"):
        client.post(URL, json={"model": "m", "messages": []})
    run = RunStore().load("demo")
    assert run.calls[0].failed
    assert run.stop_reason == "ConnectError: no route"
