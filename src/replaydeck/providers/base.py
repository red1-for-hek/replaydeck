"""What replaydeck needs to know about a model API.

To support another API, subclass ``Provider`` and add an instance to ``PROVIDERS`` in
``replaydeck.providers``. The HTTP recording itself is shared by all providers.
"""

import json
from abc import ABC, abstractmethod
from typing import Any, ClassVar, Literal

from replaydeck.hashing import to_json
from replaydeck.schema import Event, HttpOutcome, LLMSummary, Outcome, StreamOutcome


class Provider(ABC):
    """Describes one chat endpoint and how to read its answers."""

    name: ClassVar[str]
    path: ClassVar[str]
    stream_format: ClassVar[Literal["sse", "ndjson"]]

    @abstractmethod
    def summarize_body(self, body: dict[str, Any]) -> LLMSummary:
        """Summarise a complete response."""

    @abstractmethod
    def summarize_events(self, events: list[dict[str, Any]]) -> LLMSummary:
        """Combine streamed events into the same summary a complete response would give."""

    def summarize(self, outcome: Outcome) -> LLMSummary | None:
        """Summarise a successful response. Errors and unexpected formats have no summary."""
        try:
            if isinstance(outcome, StreamOutcome):
                return self.summarize_events(
                    [event.data for event in outcome.events if isinstance(event.data, dict)]
                )
            if isinstance(outcome, HttpOutcome) and isinstance(outcome.body, dict):
                return self.summarize_body(outcome.body) if outcome.status < 400 else None
        except (AttributeError, LookupError, TypeError, ValueError):
            # The full response is still recorded, so an odd one must not stop the recording.
            return None
        return None

    def decode_stream(self, raw: bytes, *, complete: bool = True) -> list[Event]:
        """Split a raw streamed body into events.

        If the stream was cut off, an unfinished event at the end is dropped, because no client
        would have received it as an event either.
        """
        text = raw.decode("utf-8", errors="replace").replace("\r\n", "\n")
        if not complete:
            separator = "\n" if self.stream_format == "ndjson" else "\n\n"
            text = text.rpartition(separator)[0]
        if self.stream_format == "ndjson":
            return [_event(line) for line in text.split("\n") if line.strip()]
        return [event for block in text.split("\n\n") if (event := _sse_event(block))]

    def encode_event(self, event: Event) -> bytes:
        """Turn one event back into the bytes a client expects."""
        text = to_json(event.data) if event.json_data else str(event.data)
        if self.stream_format == "ndjson":
            return f"{text}\n".encode()
        prefix = f"event: {event.name}\n" if event.name else ""
        data = "".join(f"data: {line}\n" for line in text.split("\n"))
        return f"{prefix}{data}\n".encode()


def _sse_event(block: str) -> Event | None:
    """Parse one server-sent event. Comments, used only as keep-alive signals, are dropped."""
    data: list[str] = []
    name: str | None = None
    for line in block.split("\n"):
        field, _, value = line.partition(":")
        if field == "data":
            data.append(value.removeprefix(" "))
        elif field == "event":
            name = value.strip()
    return _event("\n".join(data), name) if data else None


def _event(text: str, name: str | None = None) -> Event:
    is_json, data = parse_json(text)
    return Event(data=data, json_data=is_json, name=name)


def parse_json(text: str) -> tuple[bool, Any]:
    """Return ``(True, value)`` for valid JSON, or ``(False, text)`` for anything else."""
    try:
        return True, json.loads(text, parse_constant=_reject_constant)
    except ValueError:
        return False, text


def _reject_constant(name: str) -> None:
    raise ValueError(f"{name} is not valid JSON")
