"""Small agent pieces: tool conversion, system prompt, chat history, gateway helpers."""

from datetime import date

import pytest
from mcp.types import (
    CallToolResult,
    ImageContent,
    ListToolsResult,
    TextContent,
    Tool,
    ToolAnnotations,
)
from pytest_check import check

from eventer_agent.agent.history import ChatHistory
from eventer_agent.agent.loop import Agent, read_only_names, today_in_israel
from eventer_agent.agent.prompts import system_prompt
from eventer_agent.agent.tools import to_claude_tools
from eventer_agent.gateway.mcp_client import (
    REQUEST_TIMEOUT_SECONDS,
    McpGateway,
    ToolOutcome,
    _single_error,
    network_http,
    outcome_of,
)

pytestmark = pytest.mark.anyio

# --- tools -----------------------------------------------------------------------------


def test_only_name_description_and_input_schema_go_to_claude() -> None:
    # Arrange
    schema = {"type": "object", "properties": {"event_id": {"type": "string"}}}
    tool = Tool(
        name="get_event",
        description="Show one event.",
        input_schema=schema,
        output_schema={"type": "object"},
        annotations=ToolAnnotations(read_only_hint=True),
    )

    # Act
    converted = to_claude_tools([tool, Tool(name="ping", input_schema={"type": "object"})])

    # Assert - order kept; a missing description becomes ""
    assert converted == [
        {"name": "get_event", "description": "Show one event.", "input_schema": schema},
        {"name": "ping", "description": "", "input_schema": {"type": "object"}},
    ]


# --- system prompt ---------------------------------------------------------------------


def test_the_system_prompt_names_the_person_and_today() -> None:
    # Act
    prompt = system_prompt(name="Dana", today=date(2026, 12, 9))

    # Assert
    with check:
        assert "talking with Dana in a private chat" in prompt
    with check:
        assert "Today is 2026-12-09 (Wednesday)" in prompt
    with check:
        assert "Plain text only" in prompt


def test_the_system_prompt_knows_a_group_chat_is_public() -> None:
    # Act
    prompt = system_prompt(name="Dana", today=date(2026, 12, 9), chat="group")

    # Assert
    assert "in the party's group chat, where everyone can read your answers" in prompt


def test_only_tools_marked_read_only_count_as_read_only() -> None:
    # Arrange
    tools = [
        Tool(name="get_event", input_schema={}, annotations=ToolAnnotations(read_only_hint=True)),
        Tool(name="add_item", input_schema={}, annotations=ToolAnnotations(read_only_hint=False)),
        Tool(name="mystery", input_schema={}),  # no annotations: assume it changes data
    ]

    # Act + Assert
    assert read_only_names(tools) == frozenset({"get_event"})


def test_today_is_a_date() -> None:
    # Act + Assert - uses the Israel time zone (tzdata must be installed)
    assert isinstance(today_in_israel(), date)


# --- history ---------------------------------------------------------------------------


def test_history_keeps_the_last_turns_per_chat() -> None:
    # Arrange
    history = ChatHistory(max_turns=2)
    for n in range(3):
        history.add(1, f"q{n}", f"a{n}")
    history.add(2, "other chat", "other answer")

    # Act
    messages = history.messages(1)

    # Assert - the oldest turn fell out; chat 2 is separate
    assert messages == [
        {"role": "user", "content": "q1"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "q2"},
        {"role": "assistant", "content": "a2"},
    ]


def test_forget_clears_one_chat_and_unknown_chats_are_empty() -> None:
    # Arrange
    history = ChatHistory()
    history.add(1, "q", "a")

    # Act
    history.forget(1)
    history.forget(404)  # never seen: no error

    # Assert
    assert (history.messages(1), history.messages(404)) == ([], [])


# --- gateway helpers -------------------------------------------------------------------


def test_tool_text_is_joined_and_errors_are_flagged() -> None:
    # Arrange
    result = CallToolResult(
        content=[
            TextContent(type="text", text='{"summary": "ok"}'),
            ImageContent(type="image", data="AAAA", mime_type="image/png"),
            TextContent(type="text", text="second"),
        ],
        is_error=True,
    )

    # Act + Assert - only text parts are kept
    assert outcome_of(result) == ToolOutcome(text='{"summary": "ok"}\nsecond', is_error=True)


def test_an_empty_result_still_says_something() -> None:
    # Act + Assert - Claude's API refuses an empty tool_result text
    assert outcome_of(CallToolResult(content=[])) == ToolOutcome("(no output)", False)


def test_single_errors_are_unwrapped_from_nested_groups() -> None:
    # Arrange
    inner = KeyError("x")
    group = ExceptionGroup("outer", [ExceptionGroup("inner", [inner])])

    # Act + Assert
    assert _single_error(group) is inner


@pytest.mark.parametrize(
    "group",
    [
        ExceptionGroup("two", [KeyError("a"), ValueError("b")]),
        ExceptionGroup("outer", [ExceptionGroup("two", [KeyError("a"), KeyError("b")])]),
    ],
)
def test_several_errors_stay_a_group(group: ExceptionGroup) -> None:
    # Act + Assert
    assert _single_error(group) is None


async def test_the_network_client_sends_the_headers_and_waits_for_a_waking_server() -> None:
    # Act
    async with network_http({"Authorization": "Bearer etk_x"}) as http:
        headers, timeout = http.headers, http.timeout

    # Assert
    assert (headers["Authorization"], timeout.read) == ("Bearer etk_x", REQUEST_TIMEOUT_SECONDS)


class _PagedClient:
    async def list_tools(self) -> ListToolsResult:
        return ListToolsResult(tools=[], next_cursor="page-2")


async def test_a_paged_tool_list_fails_loudly() -> None:
    """Better than silently working with half the tools."""
    # Arrange
    gateway = McpGateway("http://unused/mcp")

    # Act + Assert
    with pytest.raises(RuntimeError, match="in pages"):
        await gateway._tools_via(_PagedClient())  # type: ignore[arg-type]


def test_an_agent_needs_at_least_one_step() -> None:
    # Act + Assert
    with pytest.raises(ValueError, match="at least 1"):
        Agent(object(), McpGateway("http://unused/mcp"), model="m", max_steps=0)  # type: ignore[arg-type]
