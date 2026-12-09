"""The agent loop against a REAL eventer-mcp, with Claude played by a script.

What's real: the gateway, MCP over HTTP, bearer-token auth, eventer-mcp's tools and
database. What's fake: only Claude's decisions (free, deterministic, no network).
"""

import json
from typing import Any

import anthropic
import httpx2
import pytest
from pytest_check import check

from eventer_agent.agent.conversation import (
    AI_TROUBLE,
    PLANNER_TROUBLE,
    Conversation,
    Incoming,
)
from eventer_agent.agent.loop import GAVE_UP, Agent
from eventer_agent.gateway.mcp_client import McpGateway
from tests.fakes import (
    NewUser,
    RaisingClaude,
    ScriptedClaude,
    calls,
    last_result_json,
    last_tool_results,
    message,
    says,
    text,
    tool_use,
)

pytestmark = pytest.mark.anyio

NYE = {"title": "New Year party", "date": "2026-12-31"}


def _agent(claude: Any, gateway: McpGateway, **kwargs: Any) -> Agent:
    return Agent(claude, gateway, model="claude-test", **kwargs)


async def _my_event_titles(gateway: McpGateway, token: str) -> list[str]:
    async with gateway.connect(token) as mcp:
        outcome = await mcp.call("list_my_events", {})
    assert not outcome.is_error, outcome.text
    return [event["title"] for event in json.loads(outcome.text)["events"]]


async def test_a_tool_call_runs_on_the_server_and_its_result_goes_back_to_claude(
    gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange
    george = await new_user("George")
    claude = ScriptedClaude([calls("create_event", **NYE), says("Done! Party created.")])

    # Act
    reply = await _agent(claude, gateway).answer(
        token=george, name="George", history=[], text="Create a NY party on Dec 31"
    )

    # Assert
    results = last_tool_results(claude.requests[1])
    with check:
        assert (reply.text, reply.stop, reply.tool_calls) == (
            "Done! Party created.",
            "done",
            ["create_event"],
        )
    with check:
        assert results[0]["is_error"] is False
    with check:
        assert "evt_" in results[0]["content"]  # the id Claude needs for its next call
    with check:
        assert await _my_event_titles(gateway, george) == ["New Year party"]


async def test_claude_can_chain_calls_using_ids_from_earlier_results(
    gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange
    george = await new_user("George")

    def add_wine(request: dict[str, Any]) -> Any:
        event_id = last_result_json(request)["event"]["id"]
        return message(tool_use("add_item", event_id=event_id, name="Wine", quantity=3))

    claude = ScriptedClaude([calls("create_event", **NYE), add_wine, says("Added wine.")])

    # Act
    reply = await _agent(claude, gateway).answer(
        token=george, name="George", history=[], text="Party + 3 wines"
    )

    # Assert
    added = last_result_json(claude.requests[2])
    assert (reply.tool_calls, added["item"]["name"]) == (["create_event", "add_item"], "Wine")


async def test_a_refused_tool_call_reaches_claude_as_an_error_with_the_fix(
    gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange
    george = await new_user("George")
    claude = ScriptedClaude(
        [calls("get_event", event_id="evt_nope00"), says("I couldn't find that event.")]
    )

    # Act
    reply = await _agent(claude, gateway).answer(
        token=george, name="George", history=[], text="Show my event"
    )

    # Assert
    result = last_tool_results(claude.requests[1])[0]
    with check:
        assert result["is_error"] is True
    with check:
        assert "list_my_events" in result["content"]  # the server's fix-it hint
    with check:
        assert reply.text == "I couldn't find that event."


async def test_each_answer_acts_as_the_token_owner_only(
    gateway: McpGateway, new_user: NewUser
) -> None:
    """The server sees whose token it is: Dana's agent can't see George's party."""
    # Arrange
    george, dana = await new_user("George"), await new_user("Dana")
    await _agent(ScriptedClaude([calls("create_event", **NYE), says("ok")]), gateway).answer(
        token=george, name="George", history=[], text="create"
    )
    claude = ScriptedClaude([calls("list_my_events"), says("You have no events.")])

    # Act
    await _agent(claude, gateway).answer(token=dana, name="Dana", history=[], text="my events?")

    # Assert
    assert last_result_json(claude.requests[1])["events"] == []


async def test_the_loop_stops_at_the_step_limit(gateway: McpGateway, new_user: NewUser) -> None:
    # Arrange - a Claude that never stops calling tools
    george = await new_user("George")
    claude = ScriptedClaude([calls("list_my_events")] * 3)

    # Act
    reply = await _agent(claude, gateway, max_steps=3).answer(
        token=george, name="George", history=[], text="loop"
    )

    # Assert
    assert (reply.text, reply.stop, len(reply.tool_calls), len(claude.requests)) == (
        GAVE_UP,
        "max_steps",
        3,
        3,
    )


async def test_claude_gets_sorted_tools_the_system_prompt_history_and_caching(
    gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange
    george = await new_user("George")
    claude = ScriptedClaude([says("Hi!")])
    history: list[Any] = [
        {"role": "user", "content": "earlier question"},
        {"role": "assistant", "content": "earlier answer"},
    ]

    # Act
    await _agent(claude, gateway).answer(token=george, name="George", history=history, text="hi")

    # Assert
    request = claude.requests[0]
    names = [tool["name"] for tool in request["tools"]]
    with check:
        assert names == sorted(names) and "create_event" in names
    with check:
        assert set(request["tools"][0]) == {"name", "description", "input_schema"}
    with check:
        assert "talking with George" in request["system"]
    with check:
        assert request["messages"] == [*history, {"role": "user", "content": "hi"}]
    with check:
        assert request["cache_control"] == {"type": "ephemeral"}
    with check:
        assert request["model"] == "claude-test"


async def test_the_tool_list_is_fetched_once_per_gateway(
    gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange
    george = await new_user("George")
    async with gateway.connect(george) as mcp:
        first = await mcp.tools()

    # Act
    async with gateway.connect(george) as mcp:
        second = await mcp.tools()

    # Assert - the same list object: no second tools/list request
    assert second is first


# --- Conversation over the real gateway: errors become friendly messages -------------


async def test_a_claude_api_error_becomes_a_friendly_message(
    gateway: McpGateway, new_user: NewUser
) -> None:
    """Raised inside the MCP connection, so it may arrive wrapped by the SDK's task group."""
    # Arrange
    george = await new_user("George")
    error = anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.test"))
    conversation = Conversation(
        _agent(RaisingClaude(error), gateway), eventer_token=george, owner_telegram_id=1
    )

    # Act
    replies = await conversation.reply_to(Incoming(chat_id=1, user_id=1, name="G", text="hi"))

    # Assert
    assert replies == [AI_TROUBLE]


async def test_an_unreachable_server_becomes_a_friendly_message() -> None:
    # Arrange
    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection refused", request=request)

    gateway = McpGateway(
        "http://127.0.0.1:9/mcp",
        make_http=lambda headers: httpx2.AsyncClient(
            transport=httpx2.MockTransport(refuse), headers=headers
        ),
    )
    conversation = Conversation(
        _agent(ScriptedClaude([]), gateway), eventer_token="etk_x", owner_telegram_id=1
    )

    # Act
    replies = await conversation.reply_to(Incoming(chat_id=1, user_id=1, name="G", text="hi"))

    # Assert
    assert replies == [PLANNER_TROUBLE]


async def test_a_cut_off_answer_is_still_sent_and_the_reason_kept(
    gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange - Claude ran out of output tokens mid-answer
    george = await new_user("George")
    claude = ScriptedClaude(
        [lambda request: message(text("Here is the long li"), stop="max_tokens")]
    )

    # Act
    reply = await _agent(claude, gateway).answer(
        token=george, name="George", history=[], text="list"
    )

    # Assert
    assert (reply.text, reply.stop) == ("Here is the long li", "max_tokens")
