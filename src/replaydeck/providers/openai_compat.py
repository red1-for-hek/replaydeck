"""OpenAI-style chat completions, also offered by Ollama, vLLM, llama.cpp and others."""

from typing import Any, ClassVar, Literal

from replaydeck.providers.base import Provider
from replaydeck.schema import LLMSummary, ToolCall, Usage


class OpenAICompat(Provider):
    name: ClassVar[str] = "openai_compat"
    path: ClassVar[str] = "/chat/completions"
    stream_format: ClassVar[Literal["sse", "ndjson"]] = "sse"

    def summarize_body(self, body: dict[str, Any]) -> LLMSummary:
        choice = body["choices"][0]
        message = choice["message"]
        return LLMSummary(
            model=body.get("model"),
            text=message.get("content") or "",
            tool_calls=[_tool_call(call) for call in message.get("tool_calls") or []],
            finish_reason=choice.get("finish_reason"),
            usage=_usage(body.get("usage")),
        )

    def summarize_events(self, events: list[dict[str, Any]]) -> LLMSummary:
        """Join the text and tool-call pieces of the first choice."""
        model: str | None = None
        finish_reason: str | None = None
        usage = Usage()
        text: list[str] = []
        calls: dict[int, dict[str, Any]] = {}
        for event in events:
            model = event.get("model") or model
            if event.get("usage"):
                usage = _usage(event["usage"])
            for choice in event.get("choices") or []:
                if choice.get("index", 0) != 0:
                    continue
                delta = choice.get("delta") or {}
                text.append(delta.get("content") or "")
                finish_reason = choice.get("finish_reason") or finish_reason
                for piece in delta.get("tool_calls") or []:
                    _add_tool_piece(calls, piece)
        return LLMSummary(
            model=model,
            text="".join(text),
            tool_calls=[
                ToolCall(id=call["id"], name=call["name"], arguments=call["arguments"])
                for _, call in sorted(calls.items())
            ],
            finish_reason=finish_reason,
            usage=usage,
        )


def _tool_call(call: dict[str, Any]) -> ToolCall:
    function = call["function"]
    return ToolCall(
        id=call.get("id"), name=function["name"], arguments=function.get("arguments") or ""
    )


def _add_tool_piece(calls: dict[int, dict[str, Any]], piece: dict[str, Any]) -> None:
    """Add one streamed piece to the tool call it belongs to, identified by ``index``."""
    call = calls.setdefault(piece.get("index", 0), {"id": None, "name": "", "arguments": ""})
    function = piece.get("function") or {}
    call["id"] = piece.get("id") or call["id"]
    call["name"] += function.get("name") or ""
    call["arguments"] += function.get("arguments") or ""


def _usage(usage: dict[str, Any] | None) -> Usage:
    usage = usage or {}
    return Usage(
        input_tokens=usage.get("prompt_tokens"), output_tokens=usage.get("completion_tokens")
    )
