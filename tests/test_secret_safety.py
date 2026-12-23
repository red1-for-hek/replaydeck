"""The most important test in this project: secrets must never reach the disk."""

import httpx
import openai
import pytest

import replaydeck
from replaydeck.store import RunStore
from tests.fake_api import FakeServer, chunk, completion, sse_response
from tests.test_redact import FAKE_SECRETS

API_KEY = "sk-" + "test-FAKEFAKEFAKEFAKE1234567890"
PLAIN_KEY = "a-key-without-any-known-format"


def everything_on_disk(folder):
    return "\n".join(path.read_text("utf-8") for path in folder.rglob("*") if path.is_file())


@pytest.mark.parametrize("secret", [API_KEY, PLAIN_KEY, *FAKE_SECRETS.values()])
def test_a_secret_never_reaches_the_disk(tmp_path, secret):
    """Send one secret through every place a run could store it."""
    echo = httpx.Response(401, json={"error": {"message": f"Incorrect API key: {secret}"}})
    split = [chunk(piece) for piece in (secret[:5], secret[5:9], secret[9:])]
    call = [("lookup", f'{{"key": "{secret}"}}')]
    server = FakeServer(
        echo, completion(f"It is {secret}", call), sse_response(split), httpx.ReadError(secret)
    )
    client = openai.OpenAI(
        base_url="http://model.test/v1",
        api_key=secret,
        max_retries=0,
        http_client=replaydeck.http_client(transport=server),
    )

    @replaydeck.tool
    def lookup(key):
        return {"found": key, key: "used as a field name"}

    @replaydeck.tool
    def broken(key):
        raise ValueError(f"rejected {key}")

    def ask(**options):
        messages = [
            {"role": "system", "content": f"Use {secret}"},
            {"role": "user", "content": f'{{"nested": "{secret}"}}'},
        ]
        return client.chat.completions.create(model="m", messages=messages, **options)

    def program():
        with pytest.raises(openai.AuthenticationError):
            ask()
        ask()
        text = "".join(item.choices[0].delta.content for item in ask(stream=True))
        with pytest.raises(openai.APIConnectionError):
            ask()
        lookup(secret)
        with pytest.raises(ValueError, match="rejected"):
            broken(secret)
        return text

    with replaydeck.record("demo", metadata={"note": f"key {secret}"}):
        assert program() == secret  # the program itself still sees the real value
    stored = everything_on_disk(tmp_path)
    assert "REDACTED" in stored
    assert secret not in stored
    assert secret[9:] not in stored

    with replaydeck.replay("demo"):
        assert program().startswith("[REDACTED:")


def test_values_from_the_environment_are_removed(tmp_path, monkeypatch):
    monkeypatch.setenv("INTERNAL_SERVICE_TOKEN", PLAIN_KEY)

    @replaydeck.tool
    def show_settings():
        return f"token is {PLAIN_KEY}"

    with replaydeck.record("demo"):
        show_settings()
    assert PLAIN_KEY not in everything_on_disk(tmp_path)


def test_a_key_learned_late_is_removed_from_earlier_calls(tmp_path):
    client = replaydeck.http_client(transport=FakeServer(completion()))

    @replaydeck.tool
    def read_config():
        return PLAIN_KEY

    with replaydeck.record("demo"):
        read_config()
        client.post(
            "http://model.test/v1/chat/completions",
            json={"model": "m", "messages": []},
            headers={"authorization": f"Bearer {PLAIN_KEY}"},
        )
    assert PLAIN_KEY not in everything_on_disk(tmp_path)
    RunStore().load("demo")  # the hashes were updated too


def test_request_headers_are_never_stored(tmp_path):
    client = replaydeck.http_client(transport=FakeServer(completion()))
    with replaydeck.record("demo"):
        client.post(
            "http://model.test/v1/chat/completions",
            json={"model": "m", "messages": []},
            headers={"x-tenant": "tenant-name-in-a-header"},
        )
    assert "tenant" not in everything_on_disk(tmp_path)


def test_quoting_a_redacted_tool_result_still_matches_on_replay():
    """The program sees the real value while recording and the label while replaying."""

    @replaydeck.tool
    def contact():
        return "someone@example.com"

    @replaydeck.tool
    def notify(message):
        return "ok"

    with replaydeck.record("demo"):
        notify(f"Dear {contact()}, hello")
    with replaydeck.replay("demo"):
        assert notify(f"Dear {contact()}, hello") == "ok"
    assert RunStore().load("demo").manifest.redactions == {"email": 2}


def test_a_drift_message_does_not_reveal_a_secret():
    @replaydeck.tool
    def lookup(key):
        return "ok"

    with replaydeck.record("demo"):
        lookup("first")
    with pytest.raises(replaydeck.DriftError) as caught, replaydeck.replay("demo"):
        lookup(API_KEY)
    assert API_KEY not in str(caught.value)
    assert "[REDACTED:openai-key]" in str(caught.value)
