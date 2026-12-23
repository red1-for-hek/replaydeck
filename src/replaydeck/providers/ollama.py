"""Ollama's own chat API (``/api/chat``)."""

from typing import Any, ClassVar, Literal

from replaydeck.hashing import to_json
from replaydeck.providers.base import Provider
from replaydeck.schema import LLMSummary, ToolCall, Usage


class Ollama(Provider):
    name: ClassVar[str] = "ollama"
    path: ClassVar[str] = "/api/chat"
    stream_format: ClassVar[Literal["sse", "ndjson"]] = "ndjson"

    def summarize_body(self, body: dict[str, Any]) -> LLMSummary:
        return self.summarize_events([body])

    def summarize_events(self, events: list[dict[str, Any]]) -> LLMSummary:
        """Join the messages. A complete response is simply a stream with one event."""
        model: str | None = None
        finish_reason: str | None = None
        usage = Usage()
        text: list[str] = []
        calls: list[ToolCall] = []
        for event in events:
            message = event.get("message") or {}
            model = event.get("model") or model
            text.append(message.get("content") or "")
            calls.extend(_tool_call(call) for call in message.get("tool_calls") or [])
            if event.get("done"):
                finish_reason = event.get("done_reason")
                usage = Usage(
                    input_tokens=event.get("prompt_eval_count"),
                    output_tokens=event.get("eval_count"),
                )
        return LLMSummary(
            model=model,
            text="".join(text),
            tool_calls=calls,
            finish_reason=finish_reason,
            usage=usage,
        )


def _tool_call(call: dict[str, Any]) -> ToolCall:
    """Ollama sends arguments as an object; store them as JSON text like other providers."""
    function = call["function"]
    return ToolCall(
        id=call.get("id"),
        name=function["name"],
        arguments=to_json(function.get("arguments") or {}),
    )
