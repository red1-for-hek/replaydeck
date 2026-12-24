"""The hook for model calls: an ``httpx`` transport that records and replays.

An ``httpx`` client hands every request, including SDK retries, to its transport. Wrapping the
transport therefore captures what really happened without changing the SDK or the agent.

Some SDKs, such as Anthropic's, use ``httpx2`` instead and refuse objects from ``httpx``. The two
libraries have the same interface, so the logic is shared: the classes whose names start with
``Base`` work with either, and ``LIBRARY`` says which one a subclass belongs to. The ``httpx2``
subclasses are in ``httpx2_transport.py``.
"""

from collections.abc import AsyncIterator, Iterator
from typing import Any, ClassVar, cast

import httpx

from replaydeck.errors import UnsupportedRequestError
from replaydeck.hashing import to_json
from replaydeck.providers import PROVIDERS, Provider, find_provider
from replaydeck.providers.base import parse_json
from replaydeck.record import PendingCall, Recorder, describe_error, expect_recorder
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
TIMEOUT_SECONDS, CONNECT_SECONDS = 600, 10


class BaseRecordedStream:
    """Passes a stream through unchanged and records it once it ends, however it ends."""

    LIBRARY: Any

    def __init__(
        self, session: Recorder, call: PendingCall, provider: Provider, response: Any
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
            for chunk in _checked(self._response, self.LIBRARY.SyncByteStream):
                self._received.append(chunk)
                yield chunk
        except Exception as error:
            self._finish(error=describe_error(error))
            raise
        self._finish(complete=True)

    async def __aiter__(self) -> AsyncIterator[bytes]:
        try:
            async for chunk in _checked(self._response, self.LIBRARY.AsyncByteStream):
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
        raw = _decompress(self.LIBRARY, self._response, b"".join(self._received))
        outcome = StreamOutcome(
            status=self._response.status_code,
            headers=_kept_headers(self._response),
            events=self._provider.decode_stream(raw, complete=complete),
            ended="complete" if complete else "error" if error else "closed",
            error=error,
        )
        self._session.finish(self._call, outcome)


class BaseReplayedStream:
    """Sends recorded events one at a time, then ends the way the recorded stream ended."""

    LIBRARY: Any

    def __init__(self, outcome: StreamOutcome, provider: Provider, request: Any) -> None:
        self._outcome = outcome
        self._provider = provider
        self._request = request

    def __iter__(self) -> Iterator[bytes]:
        for event in self._outcome.events:
            yield self._provider.encode_event(event)
        if self._outcome.error:
            raise _http_error(self.LIBRARY, self._outcome.error, self._request)

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self:
            yield chunk


class BaseSyncTransport:
    """Records or replays while a session is active, and otherwise passes requests through."""

    LIBRARY: Any
    RECORDED_STREAM: ClassVar[type[BaseRecordedStream]]
    REPLAYED_STREAM: ClassVar[type[BaseReplayedStream]]

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def handle_request(self, request: Any) -> Any:
        session = current_session()
        if session is None:
            return self._inner.handle_request(request)
        request.read()
        provider, content = _describe(session, request)
        record = session.answer("llm", provider.name, content)
        if record is not None:
            return _respond(self, record, provider, request)
        session = expect_recorder(session)
        call = session.begin("llm", provider.name, content, provider)
        try:
            response = self._inner.handle_request(request)
            if not _is_stream(response):
                raw = b"".join(_checked(response, self.LIBRARY.SyncByteStream))
                response.close()
                return _finish_response(self.LIBRARY, session, call, response, raw)
        except Exception as error:
            session.finish(call, ErrorOutcome(error=describe_error(error)))
            raise
        stream = self.RECORDED_STREAM(session, call, provider, response)
        return _with_stream(self.LIBRARY, response, stream)

    def close(self) -> None:
        self._inner.close()


class BaseAsyncTransport:
    """The same behaviour as ``BaseSyncTransport`` for asynchronous clients."""

    LIBRARY: Any
    RECORDED_STREAM: ClassVar[type[BaseRecordedStream]]
    REPLAYED_STREAM: ClassVar[type[BaseReplayedStream]]

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    async def handle_async_request(self, request: Any) -> Any:
        session = current_session()
        if session is None:
            return await self._inner.handle_async_request(request)
        await request.aread()
        provider, content = _describe(session, request)
        record = session.answer("llm", provider.name, content)
        if record is not None:
            return _respond(self, record, provider, request)
        session = expect_recorder(session)
        call = session.begin("llm", provider.name, content, provider)
        try:
            response = await self._inner.handle_async_request(request)
            if not _is_stream(response):
                raw = b"".join(
                    [chunk async for chunk in _checked(response, self.LIBRARY.AsyncByteStream)]
                )
                await response.aclose()
                return _finish_response(self.LIBRARY, session, call, response, raw)
        except Exception as error:
            session.finish(call, ErrorOutcome(error=describe_error(error)))
            raise
        stream = self.RECORDED_STREAM(session, call, provider, response)
        return _with_stream(self.LIBRARY, response, stream)

    async def aclose(self) -> None:
        await self._inner.aclose()


class RecordedStream(BaseRecordedStream, httpx.SyncByteStream, httpx.AsyncByteStream):
    LIBRARY = httpx


class ReplayedStream(BaseReplayedStream, httpx.SyncByteStream, httpx.AsyncByteStream):
    LIBRARY = httpx


class RecordingTransport(BaseSyncTransport, httpx.BaseTransport):
    LIBRARY = httpx
    RECORDED_STREAM = RecordedStream
    REPLAYED_STREAM = ReplayedStream


class AsyncRecordingTransport(BaseAsyncTransport, httpx.AsyncBaseTransport):
    LIBRARY = httpx
    RECORDED_STREAM = RecordedStream
    REPLAYED_STREAM = ReplayedStream


def _describe(session: Recorder | Replayer, request: Any) -> tuple[Provider, dict[str, Any]]:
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
    library: Any, session: Recorder, call: PendingCall, response: Any, raw: bytes
) -> Any:
    """Record a complete response and rebuild it for the program from the original bytes."""
    text = _decompress(library, response, raw).decode("utf-8", errors="replace")
    is_json, body = parse_json(text)
    outcome = HttpOutcome(
        status=response.status_code, headers=_kept_headers(response), body=body, json_body=is_json
    )
    session.finish(call, outcome)
    return _with_stream(library, response, library.ByteStream(raw))


def _respond(
    transport: BaseSyncTransport | BaseAsyncTransport,
    record: CallRecord,
    provider: Provider,
    request: Any,
) -> Any:
    """Rebuild the recorded response, or raise the recorded connection error."""
    outcome = record.outcome
    library = transport.LIBRARY
    if isinstance(outcome, StreamOutcome):
        return library.Response(
            outcome.status,
            headers=outcome.headers,
            stream=transport.REPLAYED_STREAM(outcome, provider, request),
        )
    if isinstance(outcome, HttpOutcome):
        body = (to_json(outcome.body) if outcome.json_body else str(outcome.body)).encode()
        return library.Response(outcome.status, headers=outcome.headers, content=body)
    if isinstance(outcome, ErrorOutcome):
        raise _http_error(library, outcome.error, request)
    raise AssertionError("a model call cannot have a tool result")


def _http_error(library: Any, error: ErrorInfo, request: Any) -> Exception:
    """Recreate a connection error. Only the library's transport errors are looked up by name."""
    kind = getattr(library, error.error_type, None)
    if not (isinstance(kind, type) and issubclass(kind, library.TransportError)):
        kind = library.TransportError
        return cast(Exception, kind(f"{error.error_type}: {error.message}", request=request))
    return cast(Exception, kind(error.message, request=request))


def _is_stream(response: Any) -> bool:
    content_type: str = response.headers.get("content-type", "").partition(";")[0].strip().lower()
    return response.status_code < 400 and content_type in _STREAM_TYPES


def _kept_headers(response: Any) -> dict[str, str]:
    return {name: response.headers[name] for name in _KEPT_HEADERS if name in response.headers}


def _decompress(library: Any, response: Any, raw: bytes) -> bytes:
    """Undo gzip or similar, using the same code the client would use."""
    copy = library.Response(response.status_code, headers=response.headers, content=raw)
    return cast(bytes, copy.content)


def _with_stream(library: Any, response: Any, stream: Any) -> Any:
    """Copy a response, replacing only where its bytes come from."""
    return library.Response(
        response.status_code,
        headers=response.headers,
        stream=stream,
        extensions=response.extensions,
    )


def _checked(response: Any, kind: type) -> Any:
    if not isinstance(response.stream, kind):
        raise TypeError("a synchronous transport was mixed with an asynchronous one")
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
    reject_mounts(options)
    inner = transport or httpx.HTTPTransport(verify=verify, proxy=proxy)
    options = {
        "timeout": httpx.Timeout(TIMEOUT_SECONDS, connect=CONNECT_SECONDS),
        "follow_redirects": True,
        **options,
    }
    return httpx.Client(transport=RecordingTransport(inner), **options)


def async_http_client(
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    verify: Any = True,
    proxy: Any = None,
    **options: Any,
) -> httpx.AsyncClient:
    """The asynchronous version of :func:`http_client`."""
    reject_mounts(options)
    inner = transport or httpx.AsyncHTTPTransport(verify=verify, proxy=proxy)
    options = {
        "timeout": httpx.Timeout(TIMEOUT_SECONDS, connect=CONNECT_SECONDS),
        "follow_redirects": True,
        **options,
    }
    return httpx.AsyncClient(transport=AsyncRecordingTransport(inner), **options)


def reject_mounts(options: dict[str, Any]) -> None:
    """Mounted transports would receive requests directly, without being recorded."""
    if "mounts" in options:
        raise TypeError("'mounts' is not supported because it would bypass recording")
