"""Test doubles shared by unit and integration tests."""

import copy
import inspect
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import anyio
from anthropic.types import Message, TextBlock, ToolUseBlock, Usage

from eventer_agent.agent.conversation import Account

# One scripted Claude turn: gets the request (model, system, tools, messages...) and
# returns Claude's answer. A function, so a step can use ids from earlier tool results.
# It may also return an awaitable (e.g. `hangs()`), which is awaited.
Step = Callable[[dict[str, Any]], Message | Awaitable[Message]]

# `token = await new_user("George")` (fixture in tests/integration/conftest.py)
NewUser = Callable[[str], Awaitable[str]]


def message(*blocks: TextBlock | ToolUseBlock, stop: str | None = None) -> Message:
    """A Claude response. stop defaults to tool_use when there's a tool call, else end_turn."""
    has_tool = any(block.type == "tool_use" for block in blocks)
    return Message(
        id="msg_test",
        type="message",
        role="assistant",
        model="claude-test",
        content=list(blocks),
        stop_reason=stop or ("tool_use" if has_tool else "end_turn"),  # type: ignore[arg-type]
        stop_sequence=None,
        usage=Usage(input_tokens=100, output_tokens=20, cache_read_input_tokens=80),
    )


def text(value: str) -> TextBlock:
    return TextBlock(type="text", text=value)


_tool_ids = iter(range(1, 1_000_000))


def tool_use(tool: str, /, **arguments: Any) -> ToolUseBlock:
    """Positional-only `tool`, so a tool argument may itself be called `name`."""
    return ToolUseBlock(id=f"toolu_{next(_tool_ids)}", type="tool_use", name=tool, input=arguments)


def says(value: str) -> Step:
    return lambda request: message(text(value))


def calls(tool: str, /, **arguments: Any) -> Step:
    return lambda request: message(tool_use(tool, **arguments))


def fails(error: Exception) -> Step:
    """A Claude call that raises (API down, rate limit...)."""

    def step(request: dict[str, Any]) -> Message:
        raise error

    return step


def hangs(seconds: float = 3600) -> Step:
    """A Claude call that doesn't come back (for time-limit tests)."""

    async def wait() -> Message:
        await anyio.sleep(seconds)
        raise AssertionError("should have been cancelled by the time limit")

    return lambda request: wait()


def last_tool_results(request: dict[str, Any]) -> list[dict[str, Any]]:
    """The tool_result blocks the loop sent in this request (its last user message)."""
    content = request["messages"][-1]["content"]
    return [block for block in content if block["type"] == "tool_result"]


def last_result_json(request: dict[str, Any]) -> dict[str, Any]:
    return json.loads(last_tool_results(request)[0]["content"])


@dataclass
class ScriptedClaude:
    """Plays Claude from a script, one step per call, and records every request.
    Requests are deep-copied: the loop keeps appending to its messages list."""

    steps: Sequence[Step]
    requests: list[dict[str, Any]] = field(default_factory=list)

    async def create(self, **kwargs: Any) -> Message:
        self.requests.append(copy.deepcopy(kwargs))
        index = len(self.requests) - 1
        if index >= len(self.steps):
            raise AssertionError(
                f"Claude was called {index + 1} times; the script has {len(self.steps)}"
            )
        result = self.steps[index](kwargs)
        return await result if inspect.isawaitable(result) else result


@dataclass
class RaisingClaude:
    error: Exception

    async def create(self, **kwargs: Any) -> Message:
        raise self.error


@dataclass(frozen=True)
class OneAccount:
    """Accounts with a single account: `owner_id` acts with `token`; nobody else has one."""

    token: str
    owner_id: int | None
    display_name: str | None = None

    async def account_for(self, user_id: int) -> Account | None:
        if self.owner_id is None or user_id != self.owner_id:
            return None
        return Account(token=self.token, display_name=self.display_name)
