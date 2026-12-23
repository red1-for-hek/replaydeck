"""Small stand-ins for model servers, used instead of a network connection."""

import json

import httpx


def completion(text="Hello", tool_calls=None, finish_reason="stop", model="model-a"):
    """An OpenAI-style response body."""
    message = {"role": "assistant", "content": text}
    if tool_calls:
        message["tool_calls"] = [
            {
                "id": f"call_{index}",
                "type": "function",
                "function": {"name": name, "arguments": arguments},
            }
            for index, (name, arguments) in enumerate(tool_calls)
        ]
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 1,
        "model": model,
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
        "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
    }


def chunk(content=None, finish_reason=None, **delta):
    """One OpenAI-style streaming event."""
    if content is not None:
        delta["content"] = content
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "model-a",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }


def sse(chunks, done=True):
    """Encode events the way an OpenAI-style server does."""
    lines = [f"data: {json.dumps(item)}\n\n" for item in chunks]
    return "".join([*lines, "data: [DONE]\n\n" if done else ""]).encode()


def sse_response(chunks):
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(chunks))


class FakeServer(httpx.MockTransport):
    """Returns the given responses in order. Exceptions in the list are raised."""

    def __init__(self, *responses):
        self.remaining = list(responses)
        self.requests = []
        super().__init__(self._respond)

    def _respond(self, request):
        self.requests.append(request)
        response = self.remaining.pop(0)
        if isinstance(response, Exception):
            raise response
        if isinstance(response, dict):
            return httpx.Response(200, json=response)
        return response


class BrokenStream(httpx.SyncByteStream, httpx.AsyncByteStream):
    """Sends some bytes and then loses the connection."""

    def __init__(self, *parts):
        self.parts = parts

    def __iter__(self):
        yield from self.parts
        raise httpx.ReadError("connection lost")

    async def __aiter__(self):
        for part in self.parts:
            yield part
        raise httpx.ReadError("connection lost")
