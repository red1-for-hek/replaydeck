"""The hook for model calls: an ``httpx`` transport that records and replays.

An ``httpx`` client hands every request, including SDK retries, to its transport. Wrapping the
transport therefore captures what really happened without changing the SDK or the agent.
"""

from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx

from replaydeck.errors import UnsupportedRequestError
from replaydeck.hashing import to_json
from replaydeck.providers import PROVIDERS, Provider, find_provider
from replaydeck.providers.base import parse_json
from replaydeck.record import PendingCall, Recorder, describe_error
from replaydeck.replay import Replayer
from replaydeck.schema import (
    CallRecord,
    ErrorInfo,
    ErrorOutcome,
    HttpOutcome,
    StreamOutcome,
)
from replaydeck.session import current_session

# Only headers that change how a client behaves are kept. Others can identify an account.
_KEPT_HEADERS = ("content-type", "location", "retry-after", "retry-after-ms", "x-should-retry")
_KEY_HEADERS = ("authorization", "x-api-key", "api-key")
_STREAM_TYPES = ("text/event-stream", "application/x-ndjson")
# Local models can take minutes to answer, so the httpx default of 5 seconds is too short.
_TIMEOUT = httpx.Timeout(600, connect=10)


class RecordingTransport(httpx.BaseTransport):
    """Records or replays while a session is active, and otherwise passes requests through."""

    def __init__(self, inner: httpx.BaseTransport) -> None:
        self._inner = inner

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        session = current_session()
        if session is None:
            return self._inner.handle_request(request)
        request.read()
        provider, content = _describe(session, request)
        if isinstance(session, Replayer):
            return _respond(session.next_call("llm", provider.name, content), provider, request)
        call = session.begin("llm", provider.name, content, provider)
        try:
            response = self._inner.handle_request(request)
            if not _is_stream(response):
                raw = b"".join(_sync_stream(response))
                response.close()
                return _finish_response(session, call, response, raw)
        except Exception as error:
            session.finish(call, ErrorOutcome(error=describe_error(error)))
            raise
        stream = _RecordedStream(session, call, provider, response)
        return _with_stream(response, stream)

    def close(self) -> None:
        self._inner.close()


class AsyncRecordingTransport(httpx.AsyncBaseTransport):
    """The same behaviour as ``RecordingTransport`` for asynchronous clients."""

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self._inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        session = current_session()
        if session is None:
            return await self._inner.handle_async_request(request)
        await request.aread()
        provider, content = _describe(session, request)
        if isinstance(session, Replayer):
            return _respond(session.next_call("llm", provider.name, content), provider, request)
        call = session.begin("llm", provider.name, content, provider)
        try:
            response = await self._inner.handle_async_request(request)
            if not _is_stream(response):
                raw = b"".join([chunk async for chunk in _async_stream(response)])
                await response.aclose()
                return _finish_response(session, call, response, raw)
        except Exception as error:
            session.finish(call, ErrorOutcome(error=describe_error(error)))
            raise
        stream = _RecordedStream(session, call, provider, response)
        return _with_stream(response, stream)

    async def aclose(self) -> None:
        await self._inner.aclose()


class _RecordedStream(httpx.SyncByteStream, httpx.AsyncByteStream):
    """Passes a stream through unchanged and records it once it ends, however it ends."""

    def __init__(
        self, session: Recorder, call: PendingCall, provider: Provider, response: httpx.Response
    ) -> None:
        self._session = session
        self._call = call
        self._provider = provider
        self._response = response
        self._received: list[bytes] = []
        self._finished = False
        session.track_stream(call, self._finish)

    def __iter__(self) -> Iterator[bytes]:
        try:
            for chunk in _sync_stream(self._response):
                self._received.append(chunk)
                yield chunk
        except Exception as error:
            self._finish(error=describe_error(error))
            raise
        self._finish(complete=True)

    async def __aiter__(self) -> AsyncIterator[bytes]:
        try:
            async for chunk in _async_stream(self._response):
                self._received.append(chunk)
                yield chunk
        except Exception as error:
            self._finish(error=describe_error(error))
            raise
        self._finish(complete=True)

    def close(self) -> None:
        self._response.close()
        self._finish()

    async def aclose(self) -> None:
        await self._response.aclose()
        self._finish()

    def _finish(self, *, complete: bool = False, error: ErrorInfo | None = None) -> None:
        """Record the stream. Only the first call counts; without arguments it was cut short."""
        if self._finished:
            return
        self._finished = True
        raw = _decompress(self._response, b"".join(self._received))
        outcome = StreamOutcome(
            status=self._response.status_code,
            headers=_kept_headers(self._response),
            events=self._provider.decode_stream(raw, complete=complete),
            ended="complete" if complete else "error" if error else "closed",
            error=error,
        )
        self._session.finish(self._call, outcome)


class _ReplayedStream(httpx.SyncByteStream, httpx.AsyncByteStream):
    """Sends recorded events one at a time, then ends the way the recorded stream ended."""

    def __init__(self, outcome: StreamOutcome, provider: Provider, request: httpx.Request) -> None:
        self._outcome = outcome
        self._provider = provider
        self._request = request

    def __iter__(self) -> Iterator[bytes]:
        for event in self._outcome.events:
            yield self._provider.encode_event(event)
        if self._outcome.error:
            raise _http_error(self._outcome.error, self._request)

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self:
            yield chunk


def _describe(
    session: Recorder | Replayer, request: httpx.Request
) -> tuple[Provider, dict[str, Any]]:
    """Identify the provider and extract the part of the request that is recorded."""
    for header in _KEY_HEADERS:
        # A server may repeat the key in an error message, so its exact value is also removed.
        session.redactor.add_known_secret(request.headers.get(header, "").rpartition(" ")[2])
    provider = find_provider(request.method, request.url.path)
    is_json, body = parse_json(request.content.decode("utf-8", errors="replace"))
    if provider is None or not is_json or not isinstance(body, dict):
        supported = ", ".join(f"POST ...{item.path}" for item in PROVIDERS)
        error = UnsupportedRequestError(
            f"cannot record or replay {request.method} {request.url.path} (supported: {supported})"
        )
        session.fail(error)
        raise error
    return provider, {"path": provider.path, "body": body}


def _finish_response(
    session: Recorder, call: PendingCall, response: httpx.Response, raw: bytes
) -> httpx.Response:
    """Record a complete response and rebuild it for the program from the original bytes."""
    text = _decompress(response, raw).decode("utf-8", errors="replace")
    is_json, body = parse_json(text)
    outcome = HttpOutcome(
        status=response.status_code, headers=_kept_headers(response), body=body, json_body=is_json
    )
    session.finish(call, outcome)
    return _with_stream(response, httpx.ByteStream(raw))


def _respond(record: CallRecord, provider: Provider, request: httpx.Request) -> httpx.Response:
    """Rebuild the recorded response, or raise the recorded connection error."""
    outcome = record.outcome
    if isinstance(outcome, StreamOutcome):
        return httpx.Response(
            outcome.status,
            headers=outcome.headers,
            stream=_ReplayedStream(outcome, provider, request),
        )
    if isinstance(outcome, HttpOutcome):
        body = (to_json(outcome.body) if outcome.json_body else str(outcome.body)).encode()
        return httpx.Response(outcome.status, headers=outcome.headers, content=body)
    if isinstance(outcome, ErrorOutcome):
        raise _http_error(outcome.error, request)
    raise AssertionError("a model call cannot have a tool result")


def _http_error(error: ErrorInfo, request: httpx.Request) -> httpx.TransportError:
    """Recreate a connection error. Only ``httpx`` transport errors are looked up by name."""
    kind = getattr(httpx, error.error_type, None)
    if isinstance(kind, type) and issubclass(kind, httpx.TransportError):
        return kind(error.message, request=request)
    return httpx.TransportError(f"{error.error_type}: {error.message}", request=request)


def _is_stream(response: httpx.Response) -> bool:
    content_type = response.headers.get("content-type", "").partition(";")[0].strip().lower()
    return response.status_code < 400 and content_type in _STREAM_TYPES


def _kept_headers(response: httpx.Response) -> dict[str, str]:
    return {name: response.headers[name] for name in _KEPT_HEADERS if name in response.headers}


def _decompress(response: httpx.Response, raw: bytes) -> bytes:
    """Undo gzip or similar, using the same code the client would use."""
    return httpx.Response(response.status_code, headers=response.headers, content=raw).content


def _with_stream(
    response: httpx.Response, stream: httpx.SyncByteStream | httpx.AsyncByteStream
) -> httpx.Response:
    """Copy a response, replacing only where its bytes come from."""
    return httpx.Response(
        response.status_code,
        headers=response.headers,
        stream=stream,
        extensions=response.extensions,
    )


def _sync_stream(response: httpx.Response) -> httpx.SyncByteStream:
    if not isinstance(response.stream, httpx.SyncByteStream):
        raise TypeError("the wrapped transport returned an asynchronous stream")
    return response.stream


def _async_stream(response: httpx.Response) -> httpx.AsyncByteStream:
    if not isinstance(response.stream, httpx.AsyncByteStream):
        raise TypeError("the wrapped transport returned a synchronous stream")
    return response.stream


def transport(
    inner: httpx.BaseTransport | None = None, *, verify: Any = True, proxy: Any = None
) -> RecordingTransport:
    """A transport for any ``httpx`` client, such as ``ollama.Client(transport=transport())``."""
    return RecordingTransport(inner or httpx.HTTPTransport(verify=verify, proxy=proxy))


def async_transport(
    inner: httpx.AsyncBaseTransport | None = None, *, verify: Any = True, proxy: Any = None
) -> AsyncRecordingTransport:
    """The asynchronous version of :func:`transport`."""
    return AsyncRecordingTransport(inner or httpx.AsyncHTTPTransport(verify=verify, proxy=proxy))


def http_client(
    *,
    transport: httpx.BaseTransport | None = None,
    verify: Any = True,
    proxy: Any = None,
    **options: Any,
) -> httpx.Client:
    """An ``httpx.Client`` to give to an SDK: ``OpenAI(http_client=http_client())``.

    Proxies must be passed explicitly: ``httpx`` ignores proxy environment variables when a
    client has its own transport.
    """
    _reject_mounts(options)
    inner = transport or httpx.HTTPTransport(verify=verify, proxy=proxy)
    options = {"timeout": _TIMEOUT, "follow_redirects": True, **options}
    return httpx.Client(transport=RecordingTransport(inner), **options)


def async_http_client(
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    verify: Any = True,
    proxy: Any = None,
    **options: Any,
) -> httpx.AsyncClient:
    """The asynchronous version of :func:`http_client`."""
    _reject_mounts(options)
    inner = transport or httpx.AsyncHTTPTransport(verify=verify, proxy=proxy)
    options = {"timeout": _TIMEOUT, "follow_redirects": True, **options}
    return httpx.AsyncClient(transport=AsyncRecordingTransport(inner), **options)


def _reject_mounts(options: dict[str, Any]) -> None:
    """Mounted transports would receive requests directly, without being recorded."""
    if "mounts" in options:
        raise TypeError("'mounts' is not supported because it would bypass recording")
