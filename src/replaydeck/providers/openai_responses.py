"""OpenAI's Responses API, the newer alternative to chat completions."""

from typing import Any, ClassVar, Literal

from replaydeck.providers.base import Provider
from replaydeck.schema import LLMSummary, ToolCall, Usage

_FINAL_EVENTS = ("response.completed", "response.incomplete", "response.failed")


class OpenAIResponses(Provider):
    name: ClassVar[str] = "openai_responses"
    path: ClassVar[str] = "/responses"
    stream_format: ClassVar[Literal["sse", "ndjson"]] = "sse"

    def summarize_body(self, body: dict[str, Any]) -> LLMSummary:
        items = body["output"]
        parts = [part for item in items for part in item.get("content") or []]
        usage = body.get("usage") or {}
        return LLMSummary(
            model=body.get("model"),
            text="".join(part["text"] for part in parts if part.get("type") == "output_text"),
            tool_calls=[
                ToolCall(id=item["call_id"], name=item["name"], arguments=item["arguments"])
                for item in items
                if item["type"] == "function_call"
            ],
            finish_reason=(body.get("incomplete_details") or {}).get("reason")
            or body.get("status"),
            usage=Usage(
                input_tokens=usage.get("input_tokens"), output_tokens=usage.get("output_tokens")
            ),
        )

    def summarize_events(self, events: list[dict[str, Any]]) -> LLMSummary:
        """Use the last event, which repeats the whole response, or what arrived before a cut."""
        for event in reversed(events):
            if event.get("type") in _FINAL_EVENTS:
                return self.summarize_body(event["response"])
        started: dict[str, Any] = next(
            (event["response"] for event in events if "response" in event), {}
        )
        finished = [
            event["item"] for event in events if event.get("type") == "response.output_item.done"
        ]
        summary = self.summarize_body(
            {
                "model": started.get("model"),
                "output": [item for item in finished if item["type"] == "function_call"],
            }
        )
        text = "".join(
            event["delta"] for event in events if event.get("type") == "response.output_text.delta"
        )
        return summary.model_copy(update={"text": text})
