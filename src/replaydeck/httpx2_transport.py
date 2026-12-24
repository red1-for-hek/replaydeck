"""The model-call hook for SDKs built on ``httpx2``, such as Anthropic's. See ``transport.py``.

This module is only imported when it is needed, because ``httpx2`` comes with those SDKs and is
not a dependency of replaydeck.
"""

from typing import Any

import httpx2

from replaydeck.transport import (
    CONNECT_SECONDS,
    TIMEOUT_SECONDS,
    BaseAsyncTransport,
    BaseRecordedStream,
    BaseReplayedStream,
    BaseSyncTransport,
    reject_mounts,
)


class RecordedStream(BaseRecordedStream, httpx2.SyncByteStream, httpx2.AsyncByteStream):
    LIBRARY = httpx2


class ReplayedStream(BaseReplayedStream, httpx2.SyncByteStream, httpx2.AsyncByteStream):
    LIBRARY = httpx2


class RecordingTransport(BaseSyncTransport, httpx2.BaseTransport):
    LIBRARY = httpx2
    RECORDED_STREAM = RecordedStream
    REPLAYED_STREAM = ReplayedStream


class AsyncRecordingTransport(BaseAsyncTransport, httpx2.AsyncBaseTransport):
    LIBRARY = httpx2
    RECORDED_STREAM = RecordedStream
    REPLAYED_STREAM = ReplayedStream


def _defaults() -> dict[str, Any]:
    timeout = httpx2.Timeout(TIMEOUT_SECONDS, connect=CONNECT_SECONDS)
    return {"timeout": timeout, "follow_redirects": True}


def httpx2_client(
    *,
    transport: httpx2.BaseTransport | None = None,
    verify: Any = True,
    proxy: Any = None,
    **options: Any,
) -> httpx2.Client:
    """An ``httpx2.Client`` to give to an SDK: ``Anthropic(http_client=httpx2_client())``."""
    reject_mounts(options)
    inner = transport or httpx2.HTTPTransport(verify=verify, proxy=proxy)
    return httpx2.Client(transport=RecordingTransport(inner), **{**_defaults(), **options})


def async_httpx2_client(
    *,
    transport: httpx2.AsyncBaseTransport | None = None,
    verify: Any = True,
    proxy: Any = None,
    **options: Any,
) -> httpx2.AsyncClient:
    """The asynchronous version of :func:`httpx2_client`."""
    reject_mounts(options)
    inner = transport or httpx2.AsyncHTTPTransport(verify=verify, proxy=proxy)
    return httpx2.AsyncClient(
        transport=AsyncRecordingTransport(inner), **{**_defaults(), **options}
    )
