"""Anthropic's Messages API."""

from typing import Any, ClassVar, Literal

from replaydeck.hashing import to_json
from replaydeck.providers.base import Provider
from replaydeck.schema import LLMSummary, ToolCall, Usage


class Anthropic(Provider):
    name: ClassVar[str] = "anthropic"
    path: ClassVar[str] = "/v1/messages"
    stream_format: ClassVar[Literal["sse", "ndjson"]] = "sse"

    def summarize_body(self, body: dict[str, Any]) -> LLMSummary:
        blocks = body["content"]
        return LLMSummary(
            model=body.get("model"),
            text="".join(block["text"] for block in blocks if block["type"] == "text"),
            tool_calls=[
                ToolCall(id=block["id"], name=block["name"], arguments=to_json(block["input"]))
                for block in blocks
                if block["type"] == "tool_use"
            ],
            finish_reason=body.get("stop_reason"),
            usage=_usage(body.get("usage") or {}),
        )

    def summarize_events(self, events: list[dict[str, Any]]) -> LLMSummary:
        """Rebuild the message from its content blocks, which are streamed piece by piece."""
        model: str | None = None
        finish_reason: str | None = None
        usage: dict[str, Any] = {}
        text: list[str] = []
        calls: dict[int, dict[str, str]] = {}
        for event in events:
            kind = event.get("type")
            if kind == "message_start":
                model = event["message"].get("model")
                usage.update(event["message"].get("usage") or {})
            elif kind == "content_block_start":
                block = event["content_block"]
                text.append(block.get("text") or "")
                if block["type"] == "tool_use":
                    calls[event["index"]] = {"id": block["id"], "name": block["name"], "json": ""}
            elif kind == "content_block_delta":
                delta = event["delta"]
                text.append(delta.get("text") or "")
                if delta["type"] == "input_json_delta" and event["index"] in calls:
                    calls[event["index"]]["json"] += delta["partial_json"]
            elif kind == "message_delta":
                finish_reason = event["delta"].get("stop_reason") or finish_reason
                usage.update(event.get("usage") or {})
        return LLMSummary(
            model=model,
            text="".join(text),
            tool_calls=[
                # A tool without arguments is streamed as no JSON at all.
                ToolCall(id=call["id"], name=call["name"], arguments=call["json"] or "{}")
                for _, call in sorted(calls.items())
            ],
            finish_reason=finish_reason,
            usage=_usage(usage),
        )


def _usage(usage: dict[str, Any]) -> Usage:
    """Count cached input too, as OpenAI does, so that totals of the two can be compared."""
    fields = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    counts = [usage[field] for field in fields if usage.get(field) is not None]
    return Usage(
        input_tokens=sum(counts) if counts else None, output_tokens=usage.get("output_tokens")
    )
