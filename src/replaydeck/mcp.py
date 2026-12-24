"""Record and replay tools that come from an MCP server.

Needs the ``mcp`` package. During a replay the server does not have to run.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from mcp.types import CallToolResult, ListToolsResult

from replaydeck.errors import RecordingError
from replaydeck.session import current_session
from replaydeck.tools import run_dynamic_tool

LIST_TOOLS = "mcp tools/list"


class McpTools:
    """Wraps a connected ``ClientSession``; its two methods work like the session's own.

    ``session`` may be ``None`` during a replay. Only tools are covered: prompts, resources,
    sampling and other MCP features are neither recorded nor replayed.
    """

    def __init__(self, session: Any = None) -> None:
        self._session = session

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> CallToolResult:
        """Call a tool on the server, or return the recorded result."""

        async def call() -> Any:
            return await self._connected().call_tool(name, arguments)

        return await _run(name, arguments or {}, call, CallToolResult)

    async def list_tools(self) -> ListToolsResult:
        """List the server's tools. A list with more than one page is refused, not cut short."""

        async def call() -> Any:
            result = await self._connected().list_tools()
            if _to_json(result).get("nextCursor"):
                raise _refuse("the MCP server returned its tools in several pages")
            return result

        return await _run(LIST_TOOLS, {}, call, ListToolsResult)

    def _connected(self) -> Any:
        if self._session is None:
            raise _refuse("a connected MCP session is needed to make a live call")
        return self._session


async def _run[R: (CallToolResult, ListToolsResult)](
    name: str, arguments: dict[str, Any], call: Callable[[], Awaitable[Any]], kind: type[R]
) -> R:
    async def call_as_json() -> Any:
        result = await call()
        if not isinstance(result, kind):
            raise _refuse(f"unsupported MCP answer {type(result).__name__} from {name!r}")
        return _to_json(result)

    return kind.model_validate(await run_dynamic_tool(name, arguments, call_as_json))


def _to_json(result: Any) -> dict[str, Any]:
    data: dict[str, Any] = result.model_dump(mode="json", by_alias=True, exclude_none=True)
    return data


def _refuse(message: str) -> RecordingError:
    """Also tell the session, so that the run cannot be completed as if nothing had happened."""
    error = RecordingError(message)
    if session := current_session():
        session.fail(error)
    return error
