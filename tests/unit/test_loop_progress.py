"""Progress when a tool call itself breaks off (agent/loop.py), with a fake gateway:
the real server can't be made to time out mid-call on demand."""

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
    """Every call breaks off after it was sent (e.g. read timeout on a waking server)."""

    async def tools(self) -> list[Tool]:
        return TOOLS

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        raise httpx2.ReadTimeout("no answer in time")


class BrokenGateway:
    @asynccontextmanager
    async def connect(self, token: str) -> AsyncIterator[BrokenSession]:
        yield BrokenSession()


async def _run(tool: str) -> Progress:
    agent = Agent(
        ScriptedClaude([calls(tool)]),
        cast(McpGateway, BrokenGateway()),
        model="claude-test",
    )
    progress = Progress()
    with pytest.raises(httpx2.ReadTimeout):
        await agent.answer(token="etk_x", name="G", history=[], text="hi", progress=progress)
    return progress


async def test_a_changing_call_that_breaks_off_is_left_in_flight() -> None:
    # Act
    progress = await _run("create_event")

    # Assert - the server may have saved it: the caller must say "may have happened"
    assert (progress.in_flight, progress.changes) == ("create_event", [])


async def test_a_read_only_call_that_breaks_off_changes_nothing() -> None:
    # Act
    progress = await _run("list_my_events")

    # Assert
    assert (progress.in_flight, progress.changes) == (None, [])
