"""Progress when a tool call itself breaks off (agent/loop.py), with a fake gateway:
the real server can't be made to fail mid-call on demand."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, cast

import httpx2
import pytest
from mcp.types import Tool, ToolAnnotations

from eventer_agent.agent.loop import Agent, Progress
from eventer_agent.gateway.mcp_client import McpGateway, ToolOutcome
from tests.fakes import ScriptedClaude, calls

pytestmark = pytest.mark.anyio

TOOLS = [
    Tool(name="create_event", input_schema={"type": "object"}),
    Tool(
        name="list_my_events",
        input_schema={"type": "object"},
        annotations=ToolAnnotations(read_only_hint=True),
    ),
]


class BrokenSession:
    """Every tool call fails with `error`."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    async def tools(self) -> list[Tool]:
        return TOOLS

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        raise self.error


class BrokenGateway:
    def __init__(self, error: Exception) -> None:
        self.error = error

    @asynccontextmanager
    async def connect(self, token: str) -> AsyncIterator[BrokenSession]:
        yield BrokenSession(self.error)


def _agent(tool: str, error: Exception) -> Agent:
    gateway = cast(McpGateway, BrokenGateway(error))
    return Agent(ScriptedClaude([calls(tool)]), gateway, model="claude-test")


async def _answer(agent: Agent, progress: Progress) -> None:
    await agent.answer(token="etk_x", name="G", history=[], text="hi", progress=progress)


async def test_a_changing_call_that_breaks_off_is_left_in_flight() -> None:
    # Arrange - sent, then no answer in time (e.g. a waking server)
    agent = _agent("create_event", httpx2.ReadTimeout("no answer"))
    progress = Progress()

    # Act + Assert
    with pytest.raises(httpx2.ReadTimeout):
        await _answer(agent, progress)
    assert (progress.in_flight, progress.changes) == ("create_event", [])


@pytest.mark.parametrize(
    "error", [httpx2.ConnectError("refused"), httpx2.ConnectTimeout("no route")]
)
async def test_a_call_that_never_connected_is_not_in_flight(error: Exception) -> None:
    """No connection = the server never saw it: "may have happened" would be wrong."""
    # Arrange
    agent = _agent("create_event", error)
    progress = Progress()

    # Act + Assert
    with pytest.raises(type(error)):
        await _answer(agent, progress)
    assert (progress.in_flight, progress.changes) == (None, [])


async def test_a_read_only_call_that_breaks_off_changes_nothing() -> None:
    # Arrange
    agent = _agent("list_my_events", httpx2.ReadTimeout("no answer"))
    progress = Progress()

    # Act + Assert
    with pytest.raises(httpx2.ReadTimeout):
        await _answer(agent, progress)
    assert (progress.in_flight, progress.changes) == (None, [])
