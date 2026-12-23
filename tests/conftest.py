import socket

import pytest

from replaydeck.hashing import outcome_hash, request_hash, run_hash
from replaydeck.schema import CallRecord, Run, RunManifest, ToolOutcome, Usage


@pytest.fixture(autouse=True)
def isolated_project(tmp_path, monkeypatch):
    """Run every test in an empty folder so nothing touches this repository's own runs."""
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture
def make_run():
    """Build a small valid run whose tool calls return the given values."""

    def build(name="demo", values=("sunny",)):
        calls = []
        for seq, value in enumerate(values):
            request = {"arguments": {"city": "Dhaka"}}
            outcome = ToolOutcome(value=value)
            calls.append(
                CallRecord(
                    seq=seq,
                    kind="tool",
                    name="forecast",
                    request=request,
                    request_hash=request_hash("forecast", request),
                    outcome=outcome,
                    outcome_hash=outcome_hash(outcome),
                    started_at="2026-01-01T00:00:00.000Z",
                    duration_ms=1,
                )
            )
        manifest = RunManifest(
            run=name,
            created_at="2026-01-01T00:00:00.000Z",
            replaydeck_version="0.0.0",
            models=[],
            call_count=len(calls),
            usage=Usage(),
            redactions={},
            redaction_fingerprint="sha256:0",
            metadata={},
            content_hash=run_hash(calls),
        )
        return Run(manifest=manifest, calls=calls)

    return build


@pytest.fixture
def no_network(monkeypatch):
    """Make any attempt to open a connection fail the test.

    On Windows asyncio builds its internal wake-up channel from two connected local sockets, so
    connections made by ``socket.socketpair`` itself are allowed.
    """
    connect, socketpair = socket.socket.connect, socket.socketpair

    def refuse(*_args, **_kwargs):
        raise AssertionError("replay tried to use the network")

    def make_pair(*args, **kwargs):
        with monkeypatch.context() as allowed:
            allowed.setattr("socket.socket.connect", connect)
            return socketpair(*args, **kwargs)

    monkeypatch.setattr("socket.socketpair", make_pair)
    monkeypatch.setattr("socket.socket.connect", refuse)
    monkeypatch.setattr("socket.getaddrinfo", refuse)
