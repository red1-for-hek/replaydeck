import pytest

import replaydeck
from replaydeck.cli import main
from replaydeck.counterfactual import edit_run, error_outcome
from replaydeck.diff import diff_runs, render_text
from replaydeck.errors import DriftError, RecordingError, ReplaydeckError
from replaydeck.schema import ToolOutcome
from replaydeck.store import RunStore
from tests import scripted_agent
from tests.fake_api import FakeServer, chunk, completion, sse_response
from tests.scripted_agent import ask, run_agent


@pytest.fixture(autouse=True)
def base():
    """model call #0 asks for a tool, #1 is the tool, #2 is the answer."""
    with replaydeck.record("base"):
        run_agent(ask("Dhaka"), completion("Yes"))
    scripted_agent.ran.clear()
    return RunStore().load("base")


def edit(run, name="dry", rain=0.0):
    edited = edit_run(run, name, {1: ToolOutcome(value={"city": "Dhaka", "rain": rain})})
    RunStore().save(edited)
    return RunStore().load(name)


def test_an_edited_run_is_labelled_and_the_source_is_unchanged(base, capsys):
    edited = edit(base)
    derived = edited.manifest.derived_from
    assert (derived.source, derived.source_hash) == ("base", base.manifest.content_hash)
    assert [(change.seq, change.tool, change.kind) for change in derived.edits] == [
        (1, "look_up", "result")
    ]
    assert RunStore().load("base") == base
    assert main(["inspect", "dry"]) == 0
    assert "SIMULATION with an edited result of call #1 (look_up)" in capsys.readouterr().out
    assert "dry is a SIMULATION" in render_text(diff_runs(base, edited))


def test_only_tool_results_can_be_edited(base):
    with pytest.raises(ReplaydeckError, match="not a tool call \\(tools: #1 look_up\\)"):
        edit_run(base, "dry", {0: ToolOutcome(value=1)})


def test_an_edit_is_redacted(base):
    key = "sk-" + "a" * 40
    edited = edit_run(base, "dry", {1: ToolOutcome(value=key)})
    assert key not in edited.model_dump_json()


def test_replaying_a_simulation_drifts_and_explains_why(base):
    edit(base)
    with pytest.raises(DriftError, match="not a plain recording: SIMULATION"):
        with replaydeck.replay("dry"):
            run_agent()


def test_a_fork_uses_the_edit_and_then_asks_the_live_model(base):
    edit(base)
    with replaydeck.fork("dry", "dry-live"):
        answer, requests = run_agent(completion("No"))
    assert (answer, requests) == ("No", 1)
    assert scripted_agent.ran == []
    forked = RunStore().load("dry-live")
    assert forked.manifest.derived_from.forked_at == 2
    assert forked.manifest.derived_from.edits
    assert '\\"rain\\": 0.0' in forked.calls[2].model_dump_json()
    with replaydeck.replay("dry-live"):  # a fork is an ordinary run from here on
        assert run_agent() == ("No", 0)


def test_a_made_up_tool_error_reaches_the_program(base):
    RunStore().save(edit_run(base, "broken", {1: error_outcome("service down")}))
    with pytest.raises(RuntimeError, match="service down"):
        with replaydeck.fork("broken", "broken-live"):
            run_agent()


def test_another_model_can_take_over_in_the_middle(base):
    with replaydeck.fork("base", "other", at=2):
        assert run_agent(completion("No"), model="model-b") == ("No", 1)
    with replaydeck.replay("other"):
        assert run_agent(model="model-b") == ("No", 0)


def test_a_fork_at_zero_keeps_tool_results_and_asks_every_question_again(base):
    with replaydeck.fork("base", "other", at=0):
        assert run_agent(ask("Dhaka"), completion("No")) == ("No", 2)
    assert scripted_agent.ran == []


def test_a_changed_prompt_before_the_fork_is_refused(base):
    with pytest.raises(DriftError, match="the input changed"):
        with replaydeck.fork("base", "other", at=2):
            run_agent(completion("No"), question="Something else?")


def test_a_program_that_never_reaches_the_fork_is_refused(base):
    with pytest.raises(DriftError, match="only 0 of the 2"):
        with replaydeck.fork("base", "other", at=2):
            pass


def test_a_tool_call_without_a_recorded_result_stops_the_fork(base):
    with pytest.raises(RecordingError, match="no unused recorded result"):
        with replaydeck.fork("base", "other", at=0):
            run_agent(ask("Sylhet"), completion("No"))
    assert scripted_agent.ran == []
    assert RunStore().load("other").partial


def test_a_recorded_result_is_used_only_once(base):
    with pytest.raises(RecordingError, match="no unused recorded result"):
        with replaydeck.fork("base", "other", at=0):
            run_agent(ask("Dhaka"), ask("Dhaka"), completion("No"))


def test_live_tools_must_be_asked_for_and_warn(base):
    with pytest.warns(replaydeck.UnsafeReplayWarning):
        with replaydeck.fork("base", "other", at=0, live_tools=True):
            run_agent(ask("Sylhet"), completion("No"))
    assert scripted_agent.ran == ["Sylhet"]


def test_a_crashed_run_continues_where_it_stopped(base):
    with pytest.raises(IndexError):
        with replaydeck.record("crashed"):
            run_agent(ask("Dhaka"))  # the fake server has no second answer
    assert [call.failed for call in RunStore().load("crashed").calls] == [False, False, True]
    with replaydeck.fork("crashed", "resumed"):
        assert run_agent(completion("Yes")) == ("Yes", 1)
    assert not RunStore().load("resumed").partial


@pytest.mark.parametrize("at", [-1, 4])
def test_a_fork_point_outside_the_run_is_refused(base, at):
    with pytest.raises(ReplaydeckError, match="cannot fork at"):
        with replaydeck.fork("base", "other", at=at):
            pass


def test_a_plain_recording_needs_a_fork_point(base):
    with pytest.raises(ReplaydeckError, match="say at which call"):
        with replaydeck.fork("base", "other"):
            pass


def test_a_fork_cannot_replace_its_source(base):
    with pytest.raises(ReplaydeckError, match="name of its own"):
        with replaydeck.fork("base", "base", at=0, overwrite=True):
            pass


def test_the_stubs_command(base, capsys):
    assert main(["stubs", "base"]) == 0
    assert capsys.readouterr().out.startswith('#1 look_up {"city":"Dhaka"} -> ')
    assert main(["stubs", "base", "--set", '1={"rain": 0}', "--save-as", "dry"]) == 0
    assert RunStore().load("dry").calls[1].outcome.value == {"rain": 0}
    assert main(["stubs", "base", "--set-error", "1=down", "--save-as", "down"]) == 0
    assert RunStore().load("down").calls[1].failed


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (["--set", "1=not json", "--save-as", "x"], "needs JSON"),
        (["--set", "one=1", "--save-as", "x"], "expected CALL="),
        (["--set", "1=1"], "--save-as is needed"),
        (["--set", "1=1", "--save-as", "base", "--overwrite"], "name of its own"),
        (["--set", "1=1", "--set", "1=2", "--save-as", "x"], "only once"),
    ],
)
def test_the_stubs_command_explains_mistakes(base, capsys, options, message):
    assert main(["stubs", "base", *options]) == 2
    assert message in capsys.readouterr().err
    assert RunStore().names() == ["base"]


def test_a_streamed_answer_can_be_forked(base):
    """The copied part is served as a stream, and the live part is recorded as one."""

    def ask(*responses):
        server = FakeServer(*responses)
        with replaydeck.http_client(transport=server) as client:
            texts = []
            for number in range(2):
                body = {"model": "m", "stream": True, "messages": [{"role": "user", "n": number}]}
                with client.stream("POST", "http://m.test/chat/completions", json=body) as reply:
                    texts.append(reply.read().decode().replace(" ", ""))  # JSON is compacted
        return texts, len(server.requests)

    first, second = [chunk("one"), chunk("", "stop")], [chunk("two"), chunk("", "stop")]
    with replaydeck.record("streamed"):
        recorded, _ = ask(sse_response(first), sse_response(first))
    with replaydeck.fork("streamed", "streamed-fork", at=1):
        forked, requests = ask(sse_response(second))
    assert forked[0] == recorded[0]
    assert "two" in forked[1]
    assert requests == 1
    with replaydeck.replay("streamed-fork"):
        assert ask() == (forked, 0)


def test_the_fork_command(base, isolated_project, capsys):
    (isolated_project / "agent.py").write_text(
        "from tests.fake_api import completion\n"
        "from tests.scripted_agent import run_agent\n"
        "print(run_agent(completion('No')))\n"
    )
    assert main(["fork", "--at", "2", "--meta", "try=1", "base", "other", "agent.py"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "('No', 1)\n"
    assert "forked 'base' into 'other' (3 call(s))" in captured.err
    assert main(["fork", "base", "again", "agent.py"]) == 2
    assert "say at which call" in capsys.readouterr().err
