import json

import pytest

from replaydeck.providers import find_provider
from replaydeck.providers.ollama import Ollama
from replaydeck.providers.openai_compat import OpenAICompat
from replaydeck.schema import Event, HttpOutcome, StreamOutcome, ToolCall, Usage
from tests.fake_api import chunk, completion, sse


@pytest.mark.parametrize(
    ("method", "path", "expected"),
    [
        ("POST", "/v1/chat/completions", "openai_compat"),
        ("POST", "/openai/deployments/x/chat/completions", "openai_compat"),
        ("POST", "/api/chat", "ollama"),
        ("GET", "/v1/chat/completions", None),
        ("POST", "/v1/embeddings", None),
    ],
)
def test_the_provider_is_chosen_by_endpoint(method, path, expected):
    provider = find_provider(method, path)
    assert (provider.name if provider else None) == expected


def test_openai_stream_and_complete_response_give_the_same_summary():
    body = completion("Hi there", [("search", '{"q": "x"}')], "tool_calls")
    call = {"index": 0, "id": "call_0", "function": {"name": "search", "arguments": '{"q":'}}
    rest = {"index": 0, "function": {"arguments": ' "x"}'}}
    events = [
        chunk("Hi "),
        chunk("there"),
        chunk(tool_calls=[call]),
        chunk(tool_calls=[rest]),
        chunk(finish_reason="tool_calls"),
        {"model": "model-a", "choices": [], "usage": body["usage"]},
    ]
    provider = OpenAICompat()
    assert provider.summarize_events(events) == provider.summarize_body(body)


def test_openai_parallel_tool_calls_are_kept_apart():
    pieces = [
        {"index": 1, "id": "b", "function": {"name": "two", "arguments": "{"}},
        {"index": 0, "id": "a", "function": {"name": "one", "arguments": "{}"}},
        {"index": 1, "function": {"arguments": "}"}},
    ]
    summary = OpenAICompat().summarize_events([chunk(tool_calls=[piece]) for piece in pieces])
    assert summary.tool_calls == [
        ToolCall(id="a", name="one", arguments="{}"),
        ToolCall(id="b", name="two", arguments="{}"),
    ]


def test_ollama_summary():
    events = [
        {"model": "m", "message": {"content": "Hi "}, "done": False},
        {
            "model": "m",
            "message": {
                "content": "you",
                "tool_calls": [{"function": {"name": "search", "arguments": {"q": "ঢাকা"}}}],
            },
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 5,
            "eval_count": 2,
        },
    ]
    summary = Ollama().summarize_events(events)
    assert (summary.text, summary.finish_reason) == ("Hi you", "stop")
    assert summary.tool_calls == [ToolCall(name="search", arguments='{"q":"ঢাকা"}')]
    assert summary.usage == Usage(input_tokens=5, output_tokens=2)


@pytest.mark.parametrize("body", [{}, {"choices": []}, {"choices": [None]}, {"choices": "x"}, []])
def test_an_unexpected_response_has_no_summary_instead_of_an_error(body):
    assert OpenAICompat().summarize(HttpOutcome(status=200, headers={}, body=body)) is None


def test_an_empty_stream_still_has_a_summary():
    outcome = StreamOutcome(status=200, headers={}, events=[], ended="closed")
    assert OpenAICompat().summarize(outcome).text == ""


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_sse_events_survive_a_round_trip(newline):
    provider = OpenAICompat()
    raw = f": keep-alive\n\nevent: note\ndata: {json.dumps({'a': 'x'})}\n\ndata: [DONE]\n\n"
    events = provider.decode_stream(raw.replace("\n", newline).encode())
    assert events == [
        Event(data={"a": "x"}, name="note"),
        Event(data="[DONE]", json_data=False),
    ]
    assert provider.decode_stream(b"".join(map(provider.encode_event, events))) == events


def test_an_event_that_was_cut_off_is_dropped():
    raw = sse([chunk("one"), chunk("two")], done=False)
    events = OpenAICompat().decode_stream(raw[:-10], complete=False)
    assert [event.data for event in events] == [chunk("one")]
    assert Ollama().decode_stream(b'{"a":1}\n{"b"', complete=False) == [Event(data={"a": 1})]


def test_numbers_that_are_not_json_are_kept_as_text():
    assert Ollama().decode_stream(b'{"a":NaN}\n') == [Event(data='{"a":NaN}', json_data=False)]
