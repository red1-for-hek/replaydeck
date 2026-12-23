import asyncio
import contextlib
import gzip
import json
import socket
import threading

import httpx
import ollama
import openai
import pytest

import replaydeck
from replaydeck.replay import replay
from replaydeck.schema import HttpOutcome, StreamOutcome
from replaydeck.store import RunStore
from tests.fake_api import (
    BrokenStream,
    FakeServer,
    chunk,
    completion,
    sse,
    sse_response,
)

MESSAGES = [{"role": "user", "content": "Hi"}]
URL = "http://model.test/v1/chat/completions"


def make_client(*responses, **options):
    """An OpenAI client whose requests are answered by the given responses."""
    server = FakeServer(*responses)
    client = openai.OpenAI(
        base_url="http://model.test/v1",
        api_key="unused",
        http_client=replaydeck.http_client(transport=server),
        **options,
    )
    return client, server


def ask(client, text="Hi", **options):
    messages = [{"role": "user", "content": text}]
    return client.chat.completions.create(model="model-a", messages=messages, **options)


def post(client, body=None):
    return client.post(URL, json=body or {"model": "model-a", "messages": MESSAGES})


def test_a_replayed_response_equals_the_recorded_one_without_network(no_network):
    client, server = make_client(completion("Hello!"))
    with replaydeck.record("demo"):
        recorded = ask(client, temperature=0.2, seed=1)
    with replaydeck.replay("demo"):
        replayed = ask(client, temperature=0.2, seed=1)
    assert replayed == recorded
    assert len(server.requests) == 1

    run = RunStore().load("demo")
    body = run.calls[0].request["body"]
    assert (body["temperature"], body["seed"]) == (0.2, 1)
    assert run.manifest.models == ["model-a"]
    assert run.manifest.usage.input_tokens == 7


def test_every_replay_returns_identical_bytes(no_network):
    client = replaydeck.http_client(transport=FakeServer(completion("ঢাকা 🌧")))
    with replaydeck.record("demo"):
        recorded = post(client)
    copies = []
    for _ in range(3):
        with replaydeck.replay("demo"):
            copies.append(post(client).content)
    assert copies[0] == copies[1] == copies[2]
    assert json.loads(copies[0]) == recorded.json()


def test_replaying_does_not_change_the_files(no_network):
    client, _ = make_client(completion())
    with replaydeck.record("demo"):
        ask(client)
    files = sorted(RunStore().path("demo").iterdir())
    before = [path.read_bytes() for path in files]
    with replaydeck.replay("demo"):
        ask(client)
    assert [path.read_bytes() for path in files] == before


def test_without_a_session_requests_pass_through():
    client, server = make_client(completion("live"))
    assert ask(client).choices[0].message.content == "live"
    assert len(server.requests) == 1
    assert RunStore().names() == []


def test_a_changed_request_raises_drift_and_shows_what_changed():
    client, _ = make_client(completion())
    with replaydeck.record("demo"):
        ask(client, "What is the weather in Dhaka?")
    with pytest.raises(replaydeck.DriftError) as caught, replaydeck.replay("demo"):
        ask(client, "What is the weather in Sylhet?")
    message = str(caught.value)
    assert "call #0" in message
    assert "body.messages[0].content" in message
    assert "Dhaka" in message
    assert "Sylhet" in message


def test_a_program_cannot_hide_drift():
    client, _ = make_client(completion(), completion())
    with replaydeck.record("demo"):
        ask(client)
    with pytest.raises(replaydeck.DriftError, match="changed"), replaydeck.replay("demo"):
        for _ in range(3):
            with contextlib.suppress(Exception):
                ask(client, "something else")


def test_drift_explains_a_later_crash():
    client, _ = make_client(completion())
    with replaydeck.record("demo"):
        ask(client)
    with pytest.raises(replaydeck.DriftError) as caught, replaydeck.replay("demo"):
        try:
            ask(client, "something else")
        except replaydeck.DriftError:
            raise SystemExit(1) from None
    assert isinstance(caught.value.__cause__, SystemExit)


def test_an_extra_call_and_a_missing_call_are_drift():
    client, _ = make_client(completion())
    with replaydeck.record("demo"):
        ask(client)
    with pytest.raises(replaydeck.DriftError, match="unexpected extra call"), replay("demo"):
        ask(client)
        ask(client)
    with pytest.raises(replaydeck.DriftError, match="1 recorded call"), replay("demo"):
        pass


def test_an_unrelated_error_in_the_program_is_not_replaced():
    client, _ = make_client(completion())
    with replaydeck.record("demo"):
        ask(client)
    with pytest.raises(ZeroDivisionError), replaydeck.replay("demo"):
        _ = 1 / 0


def test_fuzzy_mode_answers_and_reports():
    client, _ = make_client(completion("recorded"), completion("second"))
    with replaydeck.record("demo"):
        ask(client)
        ask(client)
    with replaydeck.replay("demo", mode="fuzzy") as session:
        assert ask(client, "changed").choices[0].message.content == "recorded"
    assert [drift.reason for drift in session.drifts] == ["changed_request", "unused_calls"]


def test_fuzzy_mode_still_refuses_calls_it_cannot_answer():
    client, _ = make_client(completion())
    with replaydeck.record("demo"):
        ask(client)
    with (
        pytest.raises(replaydeck.DriftError, match="unexpected extra call"),
        replaydeck.replay("demo", mode="fuzzy"),
    ):
        ask(client)
        ask(client)


def test_an_unknown_mode_is_refused():
    with pytest.raises(ValueError, match="mode must be"), replaydeck.replay("demo", mode="loose"):
        pass


def test_a_tampered_recording_raises_drift():
    client, _ = make_client(completion("The answer is 42"))
    with replaydeck.record("demo"):
        ask(client)
    calls = RunStore().path("demo") / "calls.jsonl"
    calls.write_text(calls.read_text().replace("42", "43"))
    with pytest.raises(replaydeck.DriftError, match="was changed"), replaydeck.replay("demo"):
        pass


def test_streaming_keeps_every_event_in_order(no_network):
    chunks = [chunk("One "), chunk("two "), chunk("three"), chunk(finish_reason="stop")]
    client, _ = make_client(sse_response(chunks))
    with replaydeck.record("demo"):
        recorded = list(ask(client, stream=True))
    with replaydeck.replay("demo"):
        replayed = list(ask(client, stream=True))
    assert replayed == recorded
    call = RunStore().load("demo").calls[0]
    assert [event.data for event in call.outcome.events] == [*chunks, "[DONE]"]
    assert call.summary.text == "One two three"


def test_a_stream_the_program_stops_reading_is_still_recorded(no_network):
    client, _ = make_client(sse_response([chunk("a"), chunk("b"), chunk("c")]))

    def read_one():
        return next(iter(ask(client, stream=True)))

    with replaydeck.record("demo"):
        recorded = read_one()
    with replaydeck.replay("demo"):
        assert read_one() == recorded


def test_a_broken_stream_breaks_at_the_same_event(no_network):
    broken = httpx.Response(
        200,
        headers={"content-type": "text/event-stream"},
        stream=BrokenStream(sse([chunk("a"), chunk("b")], done=False), b'data: {"cut'),
    )
    client = replaydeck.http_client(transport=FakeServer(broken))

    def read_until_broken():
        received = b""
        with (
            pytest.raises(httpx.ReadError, match="connection lost"),
            client.stream("POST", URL, json={"model": "m", "messages": []}) as response,
        ):
            for part in response.iter_bytes():
                received += part
        return received

    with replaydeck.record("demo"):
        recorded = read_until_broken()
    with replaydeck.replay("demo"):
        replayed = read_until_broken()
    assert recorded.startswith(b'data: {"id": "chatcmpl-1"')
    outcome = RunStore().load("demo").calls[0].outcome
    assert isinstance(outcome, StreamOutcome)
    assert outcome.ended == "error"
    assert replayed.count(b"data: ") == 2


def test_sdk_retries_are_recorded_and_reproduced(no_network):
    busy = httpx.Response(429, headers={"retry-after-ms": "1"}, json={"error": {"message": "busy"}})
    client, server = make_client(busy, httpx.ConnectError("refused"), completion("finally"))
    with replaydeck.record("demo"):
        assert ask(client).choices[0].message.content == "finally"
    with replaydeck.replay("demo"):
        assert ask(client).choices[0].message.content == "finally"
    assert len(server.requests) == 3
    calls = RunStore().load("demo").calls
    assert [call.attempt for call in calls] == [1, 2, 3]
    assert [call.failed for call in calls] == [True, True, False]


def test_connection_errors_replay_as_the_same_exception(no_network):
    client = replaydeck.http_client(transport=FakeServer(httpx.ConnectTimeout("too slow")))
    for session in (replaydeck.record("demo"), replaydeck.replay("demo")):
        with session, pytest.raises(httpx.ConnectTimeout, match="too slow"):
            post(client)


def test_a_compressed_response_is_stored_as_readable_text(no_network):
    body = gzip.compress(json.dumps(completion("zipped")).encode())
    headers = {"content-encoding": "gzip", "content-type": "application/json"}
    # A bare stream keeps the bytes compressed, as a real connection would.
    response = httpx.Response(200, headers=headers, stream=httpx.ByteStream(body))
    client = replaydeck.http_client(transport=FakeServer(response))
    with replaydeck.record("demo"):
        recorded = post(client).json()
    with replaydeck.replay("demo"):
        assert post(client).json() == recorded
    assert "zipped" in (RunStore().path("demo") / "calls.jsonl").read_text()


def test_a_response_that_is_not_json_is_kept_as_text(no_network):
    page = httpx.Response(502, headers={"content-type": "text/html"}, text="<h1>Bad\ngateway</h1>")
    client = replaydeck.http_client(transport=FakeServer(page))
    with replaydeck.record("demo"):
        post(client)
    with replaydeck.replay("demo"):
        response = post(client)
    assert (response.status_code, response.text) == (502, "<h1>Bad\ngateway</h1>")
    assert isinstance(RunStore().load("demo").calls[0].outcome, HttpOutcome)


def test_unsupported_endpoints_stop_the_recording_even_if_ignored():
    client, _ = make_client(completion())
    with pytest.raises(replaydeck.UnsupportedRequestError), replaydeck.record("demo"):
        with contextlib.suppress(Exception):
            client.embeddings.create(model="m", input="x")
    assert not RunStore().exists("demo")


def test_a_failing_program_leaves_the_previous_run_alone():
    client, _ = make_client(completion("old"), completion("new"))
    with replaydeck.record("demo"):
        ask(client)
    before = RunStore().load("demo")
    with pytest.raises(ZeroDivisionError), replaydeck.record("demo", overwrite=True):
        ask(client)
        _ = 1 / 0
    assert RunStore().load("demo") == before


def test_an_existing_run_is_refused_before_any_call_is_made():
    client, server = make_client(completion(), completion())
    with replaydeck.record("demo"):
        ask(client)
    with pytest.raises(replaydeck.RunExistsError), replaydeck.record("demo"):
        ask(client)
    assert len(server.requests) == 1


def test_sessions_cannot_be_nested():
    with (
        replaydeck.record("outer"),
        pytest.raises(replaydeck.ReplaydeckError, match="already active"),
        replaydeck.record("inner"),
    ):
        pass


def test_a_thread_started_during_replay_cannot_reach_the_model(no_network):
    client, server = make_client(completion("recorded"))
    with replaydeck.record("demo"):
        ask(client)
    answers = []
    with replaydeck.replay("demo"):
        thread = threading.Thread(
            target=lambda: answers.append(ask(client).choices[0].message.content)
        )
        thread.start()
        thread.join()
    assert answers == ["recorded"]
    assert len(server.requests) == 1


def test_record_works_as_a_decorator():
    client, _ = make_client(completion())

    @replaydeck.record("demo", metadata={"task": "greeting"})
    def program():
        return ask(client).choices[0].message.content

    assert program() == "Hello"
    assert RunStore().load("demo").manifest.metadata == {"task": "greeting"}


def test_async_client_and_streaming(no_network):
    server = FakeServer(completion("async"), sse_response([chunk("a"), chunk("b")]))
    client = openai.AsyncOpenAI(
        base_url="http://model.test/v1",
        api_key="unused",
        http_client=replaydeck.async_http_client(transport=server),
    )

    async def program():
        answer = await ask(client)
        stream = await ask(client, stream=True)
        return answer, [item async for item in stream]

    with replaydeck.record("demo"):
        recorded = asyncio.run(program())
    with replaydeck.replay("demo"):
        assert asyncio.run(program()) == recorded
    assert len(server.requests) == 2


def test_parallel_async_calls_are_ordered_by_start_not_by_finish(no_network):
    async def slow_first(request):
        text = json.loads(request.content)["messages"][0]["content"]
        await asyncio.sleep(0.05 if text == "first" else 0)
        return httpx.Response(200, json=completion(f"answer to {text}"))

    client = replaydeck.async_http_client(transport=httpx.MockTransport(slow_first))

    async def program():
        bodies = [
            {"model": "m", "messages": [{"role": "user", "content": text}]}
            for text in ("first", "second")
        ]
        responses = await asyncio.gather(*(client.post(URL, json=body) for body in bodies))
        return [response.json()["choices"][0]["message"]["content"] for response in responses]

    with replaydeck.record("demo"):
        recorded = asyncio.run(program())
    with replaydeck.replay("demo"):
        assert asyncio.run(program()) == recorded == ["answer to first", "answer to second"]


def test_a_cancelled_call_is_reported_instead_of_saved():
    async def never(_request):
        await asyncio.sleep(60)

    client = replaydeck.async_http_client(transport=httpx.MockTransport(never))

    async def program():
        try:
            async with asyncio.timeout(0.01):
                await client.post(URL, json={"model": "m", "messages": []})
        except TimeoutError:
            pass

    with pytest.raises(replaydeck.RecordingError, match="call #0 was cancelled"):
        with replaydeck.record("demo"):
            asyncio.run(program())


@pytest.mark.parametrize("stream", [False, True])
def test_the_ollama_client(no_network, stream):
    events = [
        {"model": "m", "message": {"role": "assistant", "content": "Hi "}, "done": False},
        {"model": "m", "message": {"role": "assistant", "content": "you"}, "done": True},
    ]
    if stream:
        lines = "".join(json.dumps(event) + "\n" for event in events)
        response = httpx.Response(200, headers={"content-type": "application/x-ndjson"}, text=lines)
    else:
        response = httpx.Response(200, json=events[1])
    client = ollama.Client(
        "http://model.test", transport=replaydeck.transport(FakeServer(response))
    )

    def program():
        answer = client.chat("m", MESSAGES, stream=stream)
        return list(answer) if stream else answer

    with replaydeck.record("demo"):
        recorded = program()
    with replaydeck.replay("demo"):
        assert program() == recorded
    assert RunStore().load("demo").calls[0].name == "ollama"


def test_clients_that_would_bypass_recording_are_refused():
    with pytest.raises(TypeError, match="bypass recording"):
        replaydeck.http_client(mounts={"http://": httpx.HTTPTransport()})


def test_the_network_guard_used_by_these_tests_really_blocks(no_network):
    """Otherwise the offline tests could pass without proving anything."""
    left, right = socket.socketpair()
    left.close()
    right.close()
    with socket.socket() as connection, pytest.raises(AssertionError, match="network"):
        connection.connect(("127.0.0.1", 9))
