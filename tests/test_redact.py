import json

import pytest
from hypothesis import given
from hypothesis import strategies as st

from replaydeck.redact import Redactor, Rule

# Built from pieces so that secret scanners do not mistake these fakes for real leaks.
FAKE_SECRETS = {
    "openai-key": "sk-" + "proj-abcdefghijklmnop1234567890",
    "anthropic-key": "sk-" + "ant-api03-abcdefghijklmnop123456",
    "github-token": "ghp" + "_abcdefghijklmnopqrstuvwxyz0123456789",
    "gitlab-token": "glpat" + "-abcdefghijklmnop1234",
    "aws-access-key": "AKIA" + "ABCDEFGHIJKLMNOP",
    "google-key": "AIza" + "abcdefghijklmnopqrstuvwxyz012345678",
    "slack-token": "xoxb" + "-1234567890-abcdefghij",
    "stripe-key": "sk" + "_live_abcdefghijklmnop1234",
    "groq-key": "gsk" + "_abcdefghijklmnopqrstuvwxyz",
    "huggingface-token": "hf" + "_abcdefghijklmnopqrstuvwxyz",
    "jwt": "eyJ" + "hbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abcdefghijk",
    "email": "someone@example.com",
}


@pytest.fixture
def redactor():
    return Redactor()


@pytest.mark.parametrize(("rule", "secret"), FAKE_SECRETS.items())
def test_known_formats_are_replaced_with_a_label(redactor, rule, secret):
    assert redactor.text(f"use {secret} now") == f"use [REDACTED:{rule}] now"
    assert redactor.counts == {rule: 1}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("password=correct-horse", "password=[REDACTED:credential]"),
        ('{"password": "x"}', '{"password": "[REDACTED:credential]"}'),
        ('{"password": 1234}', '{"password": "[REDACTED:credential]"}'),
        ('{\\"api_key\\": \\"abc\\"}', '{\\"api_key\\": \\"[REDACTED:credential]\\"}'),
        ("postgres://bob:hunter2@db/x", "postgres://bob:[REDACTED:url-password]@db/x"),
        ("Bearer abcdefghijklmnop123", "Bearer [REDACTED:bearer-token]"),
        (
            "-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----!",
            "[REDACTED:private-key]!",
        ),
        ("-----BEGIN PRIVATE KEY-----\ncut off", "[REDACTED:private-key]"),
    ],
)
def test_secrets_recognised_by_their_context(redactor, text, expected):
    assert redactor.text(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "The task-based risk-assessment is done.",
        "max_tokens: 4096",
        "Enter your password: now",
        "Meet @alice at 10:30",
        "https://example.com/a?b=c",
    ],
)
def test_ordinary_text_is_untouched(redactor, text):
    assert redactor.text(text) == text


def test_sensitive_fields_are_removed_whatever_they_contain(redactor):
    value = {"X-API-Key": "short", "password": ["a", 5], "note": "ok", "secret": None}
    assert redactor.value(value) == {
        "X-API-Key": "[REDACTED:credential]",
        "password": ["[REDACTED:credential]", "[REDACTED:credential]"],
        "note": "ok",
        "secret": None,
    }


def test_a_tool_schema_with_a_password_parameter_stays_intact(redactor):
    schema = {"properties": {"password": {"type": "string", "description": "User password"}}}
    assert redactor.value(schema) == schema


def test_json_text_and_parsed_json_get_the_same_labels(redactor):
    """Tool arguments arrive as text but are recorded as objects. Both must match on replay."""
    for arguments in ({"password": "hunter2"}, {"api_key": 'q"uote'}, {"secret": 42}):
        from_text = json.loads(redactor.text(json.dumps(arguments)))
        assert from_text == redactor.value(arguments)


def test_secrets_in_object_keys_are_removed_without_losing_entries(redactor):
    result = redactor.value({"a@example.com": 1, "b@example.com": 2})
    assert result == {"[REDACTED:email]": 1, "[REDACTED:email]~2": 2}


def test_known_values_from_the_environment_are_removed(redactor):
    redactor.add_environment_secrets(
        {"SERVICE_TOKEN": "plain-looking-value", "HOME": "/home/someone", "X_API_KEY": "ollama"}
    )
    text = "plain-looking-value /home/someone ollama"
    assert redactor.text(text) == "[REDACTED:known-secret] /home/someone ollama"


def test_custom_rules_extend_the_defaults():
    import re

    redactor = Redactor([Rule("customer-id", re.compile(r"cust_\d+"))])
    assert redactor.text("cust_42 a@b.co") == "[REDACTED:customer-id] [REDACTED:email]"
    assert redactor.fingerprint != Redactor().fingerprint
    with pytest.raises(ValueError, match="rule name"):
        Rule("Bad Name", re.compile("x"))


def _chunk(text, index=0):
    call = {"index": index, "function": {"arguments": text}}
    return {"choices": [{"index": 0, "delta": {"tool_calls": [call]}}]}


@pytest.mark.parametrize("size", [1, 2, 7, 1000])
def test_a_secret_split_across_stream_events_is_removed(redactor, size):
    text = f'{{"q": "{FAKE_SECRETS["openai-key"]}"}}'
    pieces = [text[i : i + size] for i in range(0, len(text), size)]
    events = redactor.stream([_chunk(piece) for piece in pieces])
    assert len(events) == len(pieces)
    joined = "".join(
        e["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"] for e in events
    )
    assert joined == '{"q": "[REDACTED:openai-key]"}'


def test_interleaved_parallel_streams_are_joined_separately(redactor):
    secret = FAKE_SECRETS["github-token"]
    halves = [_chunk(half, index) for half in (secret[:9], secret[9:]) for index in (0, 1)]
    stored = json.dumps(redactor.stream(halves))
    assert secret[9:] not in stored
    assert stored.count("[REDACTED:github-token]") == 2


def test_stream_pieces_that_only_look_secret_on_their_own_are_kept(redactor):
    """Judging each piece alone would remove text that a complete message keeps."""
    events = [_chunk("ri"), _chunk("sk-assessment-template-v2")]
    assert redactor.stream(events) == events


fragments = st.lists(
    st.sampled_from([*FAKE_SECRETS.values(), "password=", '"secret":"', "[REDACTED:", "]", " "])
    | st.text(max_size=5),
    max_size=8,
)


@given(fragments)
def test_redacting_twice_changes_nothing(parts):
    once = Redactor().text("".join(parts))
    assert Redactor().text(once) == once


@given(fragments)
def test_streamed_text_is_redacted_like_complete_text(parts):
    events = Redactor().stream([_chunk(part) for part in parts])
    joined = "".join(
        e["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"] for e in events
    )
    assert joined == Redactor().text("".join(parts))


@given(st.sampled_from(sorted(FAKE_SECRETS.values())), st.text(max_size=20), st.text(max_size=20))
def test_a_secret_set_apart_by_spaces_never_survives(secret, before, after):
    assert secret not in Redactor().text(f"{before} {secret} {after}")


def test_long_unbroken_text_is_processed_quickly(redactor):
    """A careless pattern takes minutes on input like an embedded image."""
    blob = "A1b2" * 250_000
    assert redactor.text(blob) == blob
