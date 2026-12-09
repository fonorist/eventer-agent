"""MCP client for eventer-mcp.

Every connection carries ONE person's bearer token, so the server applies that person's
permissions. The bot never decides who may do what; it only chooses whose token to send,
and that comes from the Telegram update, never from what the model says.

eventer-mcp is stateless (each request stands alone), so a connection is cheap: the agent
opens one per incoming message and closes it when the answer is done.
"""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult, Tool

# A sleeping Render service takes about a minute to wake up; one request may wait that long.
REQUEST_TIMEOUT_SECONDS = 90.0

# Builds the HTTP client for one connection, given the headers to send. Production uses
# a real network client; tests pass one that talks to the app in-process.
MakeHttp = Callable[[dict[str, str]], httpx2.AsyncClient]


def network_http(headers: dict[str, str]) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(headers=headers, timeout=REQUEST_TIMEOUT_SECONDS)


@dataclass(frozen=True)
class ToolOutcome:
    """What a tool call gives back to the model: its text, and whether it failed."""

    text: str
    is_error: bool


def outcome_of(result: CallToolResult) -> ToolOutcome:
    """eventer-mcp answers with text (JSON with a one-line summary and the ids the model
    needs for its next call). Errors are text too, saying how to fix the call.

    Only text parts are kept. That loses nothing for eventer-mcp: its text part IS the
    full JSON of `structured_content` (checked against the real server), and it sends no
    images or files."""
    text = "\n".join(part.text for part in result.content if part.type == "text").strip()
    return ToolOutcome(text=text or "(no output)", is_error=bool(result.is_error))


def _single_error(group: BaseExceptionGroup) -> BaseException | None:
    """The one error inside (possibly nested) one-error groups, or None if there are more."""
    error: BaseException = group
    while isinstance(error, BaseExceptionGroup):
        if len(error.exceptions) != 1:
            return None
        error = error.exceptions[0]
    return error


class McpGateway:
    def __init__(self, url: str, make_http: MakeHttp = network_http) -> None:
        self._url = url
        self._make_http = make_http
        # The tool list is the same for every person (permissions are checked per call),
        # so it's fetched once and kept until the bot restarts (every deploy restarts it;
        # a new server tool appears after the next restart). Sorted by name: Claude's
        # prompt cache only hits when the tool definitions are byte-for-byte the same.
        self._tools: list[Tool] | None = None

    @asynccontextmanager
    async def connect(self, token: str) -> AsyncIterator["McpSession"]:
        """`async with gateway.connect(token) as session:` - act as the token's owner.

        The MCP client runs a task group, which wraps ANY error raised inside the `with`
        block (even one from the Claude API) in an ExceptionGroup. We unwrap a single
        error, so callers can catch the real type (anthropic.APIError, httpx2 errors).
        """
        try:
            async with (
                self._make_http({"Authorization": f"Bearer {token}"}) as http,
                Client(streamable_http_client(self._url, http_client=http)) as client,
            ):
                yield McpSession(self, client)
        except BaseExceptionGroup as group:
            single = _single_error(group)
            if single is None:
                raise
            raise single from None

    async def _tools_via(self, client: Client) -> list[Tool]:
        if self._tools is None:
            listed = await client.list_tools()
            if listed.next_cursor is not None:
                # eventer-mcp sends all its tools at once. If it ever pages them, fail
                # loudly instead of silently working with half the tools.
                raise RuntimeError("eventer-mcp sent its tool list in pages; not supported yet")
            self._tools = sorted(listed.tools, key=lambda tool: tool.name)
        return self._tools


class McpSession:
    """One open connection, acting as one person."""

    def __init__(self, gateway: McpGateway, client: Client) -> None:
        self._gateway = gateway
        self._client = client

    async def tools(self) -> list[Tool]:
        return await self._gateway._tools_via(self._client)

    async def call(self, name: str, arguments: dict[str, object]) -> ToolOutcome:
        return outcome_of(await self._client.call_tool(name, arguments))
