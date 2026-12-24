"""Anthropic and OpenAI Responses, driven by the real SDKs. No request leaves the process."""

import asyncio
import json

import anthropic
import httpx
import httpx2
import openai
import pytest

import replaydeck
from replaydeck.diff import diff_runs
from replaydeck.store import RunStore
from tests.fake_api import FakeServer

QUESTION = [{"role": "user", "content": "Umbrella?"}]
MESSAGE = {
    "id": "msg_1",
    "type": "message",
    "role": "assistant",
    "model": "claude-test",
    "content": [
        {"type": "text", "text": "Let me look."},
        {"type": "tool_use", "id": "toolu_1", "name": "forecast", "input": {"city": "Dhaka"}},
    ],
    "stop_reason": "tool_use",
    "stop_sequence": None,
    "usage": {"input_tokens": 5, "cache_read_input_tokens": 20, "output_tokens": 9},
}
MESSAGE_EVENTS = [
    {"type": "message_start", "message": MESSAGE | {"content": [], "stop_reason": None}},
    {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
    {
        "type": "content_block_delta",
        "index": 0,
        "delta": {"type": "text_delta", "text": "Let me look."},
    },
    {"type": "content_block_stop", "index": 0},
    {
        "type": "content_block_start",
        "index": 1,
        "content_block": {"type": "tool_use", "id": "toolu_1", "name": "forecast", "input": {}},
    },
    *(
        {
            "type": "content_block_delta",
            "index": 1,
            "delta": {"type": "input_json_delta", "partial_json": piece},
        }
        for piece in ('{"city": ', '"Dhaka"}')
    ),
    {"type": "content_block_stop", "index": 1},
    {
        "type": "message_delta",
        "delta": {"stop_reason": "tool_use", "stop_sequence": None},
        "usage": {"output_tokens": 9},
    },
    {"type": "message_stop"},
]
RESPONSE = {
    "id": "resp_1",
    "object": "response",
    "created_at": 1,
    "status": "completed",
    "model": "gpt-test",
    "output": [
        {
            "type": "message",
            "id": "msg_1",
            "role": "assistant",
            "status": "completed",
            "content": [{"type": "output_text", "text": "Let me look.", "annotations": []}],
        },
        {
            "type": "function_call",
            "id": "fc_1",
            "call_id": "call_1",
            "name": "forecast",
            "arguments": '{"city":"Dhaka"}',
            "status": "completed",
        },
    ],
    "parallel_tool_calls": True,
    "tool_choice": "auto",
    "tools": [],
    "usage": {
        "input_tokens": 25,
        "output_tokens": 9,
        "total_tokens": 34,
        "input_tokens_details": {"cached_tokens": 0},
        "output_tokens_details": {"reasoning_tokens": 0},
    },
}


def named_sse(events):
    text = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)
    return {"headers": {"content-type": "text/event-stream"}, "text": text}


def claude(*responses, **options):
    remaining = list(responses)
    return anthropic.Anthropic(
        api_key="unused",
        base_url="http://model.test",
        http_client=replaydeck.httpx2_client(
            transport=httpx2.MockTransport(lambda _: httpx2.Response(**remaining.pop(0)))
        ),
        **options,
    )


def check_summary(name, provider):
    (call,) = RunStore().load(name).calls
    assert call.name == provider
    assert call.summary.text == "Let me look."
    assert [(tool.name, json.loads(tool.arguments)) for tool in call.summary.tool_calls] == [
        ("forecast", {"city": "Dhaka"})
    ]
    assert (call.summary.usage.input_tokens, call.summary.usage.output_tokens) == (25, 9)
    return call


def test_anthropic_complete_response(no_network):
    client = claude({"status_code": 200, "json": MESSAGE})

    def program():
        return client.messages.create(model="claude-test", max_tokens=50, messages=QUESTION)

    with replaydeck.record("demo"):
        recorded = program()
    with replaydeck.replay("demo"):
        assert program() == recorded
    assert check_summary("demo", "anthropic").summary.finish_reason == "tool_use"


def test_anthropic_stream(no_network):
    client = claude({"status_code": 200, **named_sse(MESSAGE_EVENTS)})

    def program():
        with client.messages.stream(
            model="claude-test", max_tokens=50, messages=QUESTION
        ) as stream:
            return [event.type for event in stream], stream.get_final_message()

    with replaydeck.record("demo"):
        recorded = program()
    with replaydeck.replay("demo"):
        assert program() == recorded
    assert recorded[1].content[1].input == {"city": "Dhaka"}
    assert check_summary("demo", "anthropic").summary.finish_reason == "tool_use"


def test_anthropic_async_and_retries(no_network, monkeypatch):
    responses = [
        {
            "status_code": 529,
            "json": {"error": {"message": "busy"}},
            "headers": {"retry-after": "0"},
        },
        {"status_code": 200, "json": MESSAGE},
    ]
    client = anthropic.AsyncAnthropic(
        api_key="unused",
        base_url="http://model.test",
        http_client=replaydeck.async_httpx2_client(
            transport=httpx2.MockTransport(lambda _: httpx2.Response(**responses.pop(0)))
        ),
    )

    async def program():
        return await client.messages.create(model="claude-test", max_tokens=50, messages=QUESTION)

    with replaydeck.record("demo"):
        recorded = asyncio.run(program())
    with replaydeck.replay("demo"):
        assert asyncio.run(program()) == recorded
    assert [call.attempt for call in RunStore().load("demo").calls] == [1, 2]


def test_a_connection_error_is_replayed_as_an_httpx2_error(no_network):
    def fail(_request):
        raise httpx2.ConnectError("no route")

    client = replaydeck.httpx2_client(transport=httpx2.MockTransport(fail))
    body = {"model": "m", "messages": []}
    with replaydeck.record("demo"), pytest.raises(httpx2.ConnectError):
        client.post("http://model.test/v1/messages", json=body)
    with replaydeck.replay("demo"), pytest.raises(httpx2.ConnectError, match="no route"):
        client.post("http://model.test/v1/messages", json=body)


def test_the_anthropic_key_is_not_stored(tmp_path):
    client = claude(
        {"status_code": 401, "json": {"error": {"message": "bad key plain-key-123456"}}}
    )
    client = client.with_options(api_key="plain-key-123456")
    with replaydeck.record("demo"), pytest.raises(anthropic.AuthenticationError):
        client.messages.create(model="m", max_tokens=5, messages=QUESTION)
    stored = "".join(path.read_text("utf-8") for path in tmp_path.rglob("*") if path.is_file())
    assert "plain-key" not in stored


@pytest.mark.parametrize("stream", [False, True])
def test_openai_responses(no_network, stream):
    events = [
        {"type": "response.created", "sequence_number": 0, "response": RESPONSE | {"output": []}},
        {"type": "response.completed", "sequence_number": 1, "response": RESPONSE},
    ]
    answer = named_sse(events) if stream else {"json": RESPONSE}
    client = openai.OpenAI(
        api_key="unused",
        base_url="http://model.test/v1",
        http_client=replaydeck.http_client(transport=FakeServer(httpx.Response(200, **answer))),
    )

    def program():
        result = client.responses.create(model="gpt-test", input="Umbrella?", stream=stream)
        return list(result) if stream else result

    with replaydeck.record("demo"):
        recorded = program()
    with replaydeck.replay("demo"):
        assert program() == recorded
    assert check_summary("demo", "openai_responses").summary.finish_reason == "completed"


def test_a_responses_stream_that_was_cut_off_still_has_a_summary():
    events = [
        {"type": "response.created", "response": RESPONSE | {"output": [], "usage": None}},
        {"type": "response.output_text.delta", "delta": "Let me "},
        {"type": "response.output_item.done", "item": RESPONSE["output"][1]},
    ]
    provider = next(item for item in replaydeck.providers.PROVIDERS if item.path == "/responses")
    summary = provider.summarize_events(events)
    assert (summary.model, summary.text) == ("gpt-test", "Let me ")
    assert summary.tool_calls[0].name == "forecast"


@pytest.mark.parametrize("api", ["anthropic", "openai_responses"])
def test_random_ids_are_not_a_divergence(api):
    """The second request repeats ids that are different in every run."""

    def conversation(suffix):
        if api == "anthropic":
            url = "http://model.test/v1/messages"
            call = MESSAGE["content"][1] | {"id": f"toolu_{suffix}"}
            result = {"type": "tool_result", "tool_use_id": call["id"], "content": "rain"}
            thought = {"type": "thinking", "thinking": "hm", "signature": suffix}
            messages = [
                {"role": "assistant", "content": [thought, call]},
                {"role": "user", "content": [result]},
            ]
            return url, {"model": "m", "messages": [*QUESTION, *messages]}, MESSAGE
        url = "http://model.test/v1/responses"
        call = RESPONSE["output"][1] | {"id": f"fc_{suffix}", "call_id": f"call_{suffix}"}
        result = {"type": "function_call_output", "call_id": call["call_id"], "output": "rain"}
        return url, {"model": "m", "input": [*QUESTION, call, result]}, RESPONSE

    for name in ("a", "b"):
        url, body, answer = conversation(name)
        client = replaydeck.http_client(transport=FakeServer(answer))
        with replaydeck.record(name):
            client.post(url, json=body)
    diff = diff_runs(RunStore().load("a"), RunStore().load("b"))
    assert not diff.diverged
    assert diff.categories == {}


def test_a_result_attached_to_another_call_is_a_difference():
    def body(first, second):
        calls = [{"type": "tool_use", "id": name, "name": "f", "input": {}} for name in "xy"]
        results = [
            {"type": "tool_result", "tool_use_id": name, "content": "rain"}
            for name in (first, second)
        ]
        return {
            "model": "m",
            "messages": [
                {"role": "assistant", "content": calls},
                {"role": "user", "content": results},
            ],
        }

    for name, order in (("a", "xy"), ("b", "yx")):
        client = replaydeck.http_client(transport=FakeServer(MESSAGE))
        with replaydeck.record(name):
            client.post("http://model.test/v1/messages", json=body(*order))
    assert "input" in diff_runs(RunStore().load("a"), RunStore().load("b")).categories


def test_an_unknown_attribute_is_a_normal_error():
    with pytest.raises(AttributeError, match="no attribute 'nothing'"):
        _ = replaydeck.nothing
