import json

import pytest

import replaydeck
from replaydeck.diff import RunDiff, diff_runs, render_text
from replaydeck.store import RunStore
from tests.fake_api import FakeServer, completion

URL = "http://model.test/v1/chat/completions"


@replaydeck.tool
def forecast(city):
    return {"city": city, "rain": True}


@replaydeck.tool
def alerts(city):
    return []


TOOLS = {"forecast": forecast, "alerts": alerts}


def run_agent(name, *answers, model="model-a", prompt="Umbrella in Dhaka?", ids="call", **settings):
    """Record a small agent: it runs the tools a model asks for until the model stops asking."""
    for number, answer in enumerate(answers):
        for index, call in enumerate(answer["choices"][0]["message"].get("tool_calls", [])):
            call["id"] = f"{ids}_{number}_{index}"  # real ids are different in every run
    client = replaydeck.http_client(transport=FakeServer(*answers))
    messages = [{"role": "user", "content": prompt}]
    with replaydeck.record(name):
        while True:
            body = {"model": model, "messages": messages, **settings}
            message = client.post(URL, json=body).json()["choices"][0]["message"]
            messages.append(message)
            if not message.get("tool_calls"):
                break
            for call in message["tool_calls"]:
                function = call["function"]
                result = TOOLS[function["name"]](**json.loads(function["arguments"]))
                messages.append(
                    {"role": "tool", "tool_call_id": call["id"], "content": json.dumps(result)}
                )
    return RunStore().load(name)


def uses(*names, city="Dhaka"):
    calls = [(name, json.dumps({"city": city})) for name in names]
    return completion("", calls, "tool_calls")


def causes(diff):
    return [step.cause for step in diff.steps]


def test_two_runs_that_behave_the_same_do_not_diverge():
    a = run_agent("a", uses("forecast"), completion("Yes"), ids="x")
    b = run_agent("b", uses("forecast"), completion("Yes"), ids="y", model="model-b", seed=3)
    diff = diff_runs(a, b)
    assert not diff.diverged
    assert set(diff.categories) == {"model", "settings"}
    assert "No divergence" in render_text(diff)


def test_a_different_answer_to_the_same_input_is_the_origin():
    a = run_agent("a", uses("forecast"), completion("Yes, take one."))
    b = run_agent("b", uses("forecast"), completion("No, it is dry."), model="model-b")
    diff = diff_runs(a, b)
    assert causes(diff) == [None, None, "origin"]
    assert (diff.first_origin, diff.first_divergence) == (2, 2)
    assert "text" in diff.categories


def test_later_steps_are_marked_as_consequences():
    a = run_agent("a", uses("forecast"), completion("Yes"))
    b = run_agent("b", uses("forecast", city="Sylhet"), completion("Yes"))
    diff = diff_runs(a, b)
    assert causes(diff) == ["origin", "inherited", "inherited"]
    assert diff.steps[0].changes[0].category == "tool_arguments"
    assert diff.steps[0].changes[0].path == "forecast[0].city"


def test_a_skipped_tool_is_traced_to_the_model_call_that_skipped_it():
    """The short run must not be lined up with the end of the long one."""
    a = run_agent("a", uses("alerts"), uses("forecast"), completion("Yes"))
    b = run_agent("b", uses("forecast"), completion("Yes"))
    diff = diff_runs(a, b)
    assert diff.first_origin == 0
    assert diff.steps[0].changes[0].category == "tool_sequence"
    assert causes(diff) == ["origin", "unmatched", "unmatched", None, "inherited"]
    assert diff.steps[1].changes[0].category == "removed"
    assert diff.steps[1].changes[0].a == '{"city":"Dhaka"}'
    assert diff.steps[2].changes[0].a == '["forecast"]'
    assert diff_runs(b, a).steps[1].changes[0].category == "added"


def test_a_changed_prompt_has_no_origin():
    a = run_agent("a", completion("Yes"))
    b = run_agent("b", completion("No"), prompt="Coat in Dhaka?")
    diff = diff_runs(a, b)
    assert (diff.diverged, diff.first_origin) == (True, None)
    assert causes(diff) == ["inherited"]
    assert "cannot be compared directly" in render_text(diff)


def test_a_tool_whose_result_varies_is_an_origin(monkeypatch):
    a = run_agent("a", uses("forecast"), completion("Yes"))
    monkeypatch.setitem(TOOLS, "forecast", replaydeck.tool(name="forecast")(lambda city: "dry"))
    b = run_agent("b", uses("forecast"), completion("Yes"))
    diff = diff_runs(a, b)
    assert causes(diff) == [None, "origin", "inherited"]
    assert diff.steps[1].changes[0].category == "tool_result"


def test_token_counts_alone_are_not_a_divergence():
    longer = completion("Yes")
    longer["usage"]["completion_tokens"] = 99
    diff = diff_runs(run_agent("a", completion("Yes")), run_agent("b", longer))
    assert not diff.diverged
    assert diff.steps[0].changes[0].category == "tokens"


def test_finish_reason_is_compared():
    diff = diff_runs(
        run_agent("a", completion("Yes")), run_agent("b", completion("Yes", None, "length"))
    )
    assert diff.first_origin == 0
    assert "finish_reason" in diff.categories


def test_errors_are_compared():
    def failing(name, message):
        @replaydeck.tool(name="save")
        def save():
            raise ValueError(message)

        with replaydeck.record(name), pytest.raises(ValueError, match=message):
            save()
        return RunStore().load(name)

    diff = diff_runs(failing("a", "disk full"), failing("b", "no access"))
    assert diff.steps[0].cause == "origin"
    assert diff.steps[0].changes[0].category == "error"


def test_a_run_compared_with_itself_has_no_changes():
    run = run_agent("a", uses("forecast", "alerts"), completion("Yes"))
    diff = diff_runs(run, run)
    assert not diff.diverged
    assert not any(step.changes for step in diff.steps)


def test_the_json_report_can_be_read_back():
    diff = diff_runs(run_agent("a", completion("Yes")), run_agent("b", completion("No")))
    assert RunDiff.model_validate_json(diff.model_dump_json()) == diff


def test_long_texts_are_shortened_around_the_difference():
    a = run_agent("a", completion("same " * 100 + "ending one"))
    b = run_agent("b", completion("same " * 100 + "ending two"))
    change = diff_runs(a, b).steps[0].changes[0]
    assert "ending one" in change.a
    assert "ending two" in change.b
    assert len(change.a) < 100


def test_recorded_text_cannot_control_the_terminal():
    a = run_agent("a", completion("\x1b[2J\x9b2J fake"))
    b = run_agent("b", completion("plain"))
    report = render_text(diff_runs(a, b))
    assert "\x1b" not in report
    assert "\x9b" not in report
