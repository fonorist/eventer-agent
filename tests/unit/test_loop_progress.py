"""Progress when a tool call itself breaks off (agent/loop.py), with a fake gateway:
the real server can't be made to fail mid-call on demand."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from typing import Any, cast

import httpx2
import pytest
from mcp.types import Tool, ToolAnnotations

from eventer_agent.agent.loop import Agent, Progress
from eventer_agent.agent.prompts import user_turn
from eventer_agent.gateway.mcp_client import McpGateway, ToolOutcome
from tests.fakes import ScriptedClaude, calls

pytestmark = pytest.mark.anyio

TOOLS = [
    # As the real server says: changes data, not destructive (so it runs without a tap).
    Tool(
        name="create_event",
        input_schema={"type": "object"},
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False),
    ),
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
    turn = user_turn(name="G", today=date(2026, 12, 12), chat="private", text="hi")
    await agent.answer(token="etk_x", history=[], turn=turn, progress=progress)


async def test_a_changing_call_that_breaks_off_is_left_in_flight() -> None:
    # Arrange - sent, then no answer in time (e.g. a waking server)
    agent = _agent("create_event", httpx2.ReadTimeout("no answer"))
    progress = Progress()

    # Act + Assert
    with pytest.raises(httpx2.ReadTimeout):
        await _answer(agent, progress)
    assert (progress.in_flight, progress.changes) == ("create_event", [])


async def test_a_read_only_call_that_breaks_off_changes_nothing() -> None:
    # Arrange
    agent = _agent("list_my_events", httpx2.ReadTimeout("no answer"))
    progress = Progress()

    # Act + Assert
    with pytest.raises(httpx2.ReadTimeout):
        await _answer(agent, progress)
    assert (progress.in_flight, progress.changes) == (None, [])
