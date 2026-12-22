"""The agent loop against a REAL eventer-mcp, with Claude played by a script.

What's real: the gateway, MCP over HTTP, bearer-token auth, eventer-mcp's tools and
database. What's fake: only Claude's decisions (free, deterministic, no network).
"""

import json
from datetime import date
from typing import Any

import anthropic
import httpx2
import pytest
from pytest_check import check
from starlette.applications import Starlette

from eventer_agent.agent.conversation import Account, Conversation, Incoming
from eventer_agent.agent.loop import (
    AWAITING_TAP,
    MAX_BATCH,
    TOO_MANY,
    Agent,
    Progress,
    Proposal,
    ProposedCall,
    read_only_names,
)
from eventer_agent.agent.prompts import SYSTEM_PROMPT, system_prompt, user_turn
from eventer_agent.agent.texts import EN, TOOL_WORDS
from eventer_agent.gateway.mcp_client import McpGateway
from eventer_agent.music.tools import NAMES as MUSIC_TOOLS
from eventer_agent.music.tools import READ_ONLY as MUSIC_READ_ONLY
from tests.fakes import (
    NewUser,
    RaisingClaude,
    ScriptedClaude,
    calls,
    fails,
    hangs,
    last_result_json,
    last_tool_results,
    message,
    says,
    text,
    tool_use,
)

pytestmark = pytest.mark.anyio

NYE = {"title": "New Year party", "date": "2026-12-31"}
TODAY = date(2026, 12, 12)
API_DOWN = anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.test"))


def _agent(claude: Any, gateway: McpGateway, **kwargs: Any) -> Agent:
    return Agent(claude, gateway, model="claude-test", **kwargs)


def _turn(text_: str = "hi", name: str = "George") -> Any:
    return user_turn(name=name, today=TODAY, chat="private", text=text_)


async def _answer(agent: Agent, token: str, text_: str = "hi", **kwargs: Any) -> Any:
    progress = Progress()
    reply = await agent.answer(
        token=token, history=[], turn=_turn(text_), progress=progress, **kwargs
    )
    return reply, progress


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
    reply, progress = await _answer(_agent(claude, gateway), george, "Create a NY party")

    # Assert
    results = last_tool_results(claude.requests[1])
    with check:
        assert (reply.text, reply.stop) == ("Done! Party created.", "done")
    with check:
        assert (progress.tool_calls, progress.changes) == (["create_event"], ["create_event"])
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
    _, progress = await _answer(_agent(claude, gateway), george, "Party + 3 wines")

    # Assert
    added = last_result_json(claude.requests[2])
    assert (progress.tool_calls, added["item"]["name"]) == (["create_event", "add_item"], "Wine")


async def test_a_refused_tool_call_reaches_claude_as_an_error_and_is_no_change(
    gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange
    george = await new_user("George")
    claude = ScriptedClaude(
        [calls("add_item", event_id="evt_nope00", name="Wine"), says("I couldn't find it.")]
    )

    # Act
    reply, progress = await _answer(_agent(claude, gateway), george, "Add wine to my event")

    # Assert
    result = last_tool_results(claude.requests[1])[0]
    with check:
        assert result["is_error"] is True
    with check:
        assert "list_my_events" in result["content"]  # the server's fix-it hint
    with check:
        assert (reply.text, progress.changes, progress.in_flight) == (
            "I couldn't find it.",
            [],
            None,
        )


async def test_read_only_tools_are_not_counted_as_changes(
    gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange
    george = await new_user("George")
    claude = ScriptedClaude([calls("list_my_events"), says("You have no events.")])

    # Act
    _, progress = await _answer(_agent(claude, gateway), george)

    # Assert
    assert (progress.tool_calls, progress.changes) == (["list_my_events"], [])


async def test_each_answer_acts_as_the_token_owner_only(
    gateway: McpGateway, new_user: NewUser
) -> None:
    """The server sees whose token it is: Dana's agent can't see George's party."""
    # Arrange
    george, dana = await new_user("George"), await new_user("Dana")
    await _answer(
        _agent(ScriptedClaude([calls("create_event", **NYE), says("ok")]), gateway), george
    )
    claude = ScriptedClaude([calls("list_my_events"), says("You have no events.")])

    # Act
    await _answer(_agent(claude, gateway), dana)

    # Assert
    assert last_result_json(claude.requests[1])["events"] == []


async def test_the_token_is_never_sent_to_claude(gateway: McpGateway, new_user: NewUser) -> None:
    # Arrange
    george = await new_user("George")
    claude = ScriptedClaude([calls("create_event", **NYE), says("Done.")])

    # Act
    await _answer(_agent(claude, gateway), george)

    # Assert - not in the system prompt, the tools, the messages or any tool result
    assert george not in json.dumps(claude.requests, default=str)


async def test_the_last_step_runs_no_tools_and_claude_sums_up(
    gateway: McpGateway, new_user: NewUser
) -> None:
    """Running a tool on the last step and then giving up would change things silently."""
    # Arrange - Claude would keep calling tools forever
    george = await new_user("George")
    claude = ScriptedClaude(
        [
            calls("create_event", **NYE),
            lambda request: message(
                text("I created the party, but ran out of steps for the wine."),
                tool_use("add_item", event_id="evt_x", name="Wine"),
            ),
        ]
    )

    # Act
    reply, progress = await _answer(_agent(claude, gateway, max_steps=2), george)

    # Assert - the second (last) call forbids tools; its tool request is ignored
    with check:
        assert [r.get("tool_choice") for r in claude.requests] == [None, {"type": "none"}]
    with check:
        assert progress.tool_calls == ["create_event"]
    with check:
        assert (reply.text, reply.stop) == (
            "I created the party, but ran out of steps for the wine.",
            "max_steps",
        )


async def test_a_one_step_agent_answers_without_tools(
    gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange
    george = await new_user("George")
    claude = ScriptedClaude([says("Hi!")])

    # Act
    reply, _ = await _answer(_agent(claude, gateway, max_steps=1), george)

    # Assert - forced to text at once, but it's a normal answer, not "out of steps"
    assert (reply.stop, claude.requests[0]["tool_choice"]) == ("done", {"type": "none"})


async def test_a_cut_off_answer_is_still_sent_and_the_reason_kept(
    gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange - Claude ran out of output tokens mid-answer
    george = await new_user("George")
    claude = ScriptedClaude(
        [lambda request: message(text("Here is the long li"), stop="max_tokens")]
    )

    # Act
    reply, _ = await _answer(_agent(claude, gateway), george)

    # Assert
    assert (reply.text, reply.stop) == ("Here is the long li", "max_tokens")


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
    await _agent(claude, gateway).answer(
        token=george, history=history, turn=_turn(), progress=Progress()
    )

    # Assert
    request = claude.requests[0]
    names = [tool["name"] for tool in request["tools"]]
    with check:
        assert names == sorted(names) and "create_event" in names
    with check:
        assert set(request["tools"][0]) == {"name", "description", "input_schema"}
    with check:  # one system block, the same for everyone, cached together with the tools
        assert request["system"] == [
            {"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}
        ]
    with check:
        assert request["messages"] == [*history, _turn()]
    with check:  # automatic caching for the messages
        assert (request["cache_control"], request["model"]) == (
            {"type": "ephemeral"},
            "claude-test",
        )
    with check:
        assert "tool_choice" not in request  # tools allowed on every step but the last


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


# --- Conversation over the real gateway: failures become friendly messages -------------


class _GeorgesChat:
    """A Conversation where every message comes from George's account (the front desk's
    lookup is tested in test_join.py)."""

    def __init__(self, conversation: Conversation, token: str) -> None:
        self._conversation = conversation
        self._account = Account(token=token, display_name="George")
        self.history = conversation.history

    async def reply_to(self, incoming: Incoming) -> str:
        return await self._conversation.reply_to(incoming, self._account)


def _conversation(claude: Any, gateway: McpGateway, token: str, **kwargs: Any) -> _GeorgesChat:
    conversation = Conversation(_agent(claude, gateway), today=lambda: TODAY, **kwargs)
    return _GeorgesChat(conversation, token)


def _hi() -> Incoming:
    return Incoming(chat_id=1, user_id=1, text="create the party")


async def test_a_claude_api_error_before_any_change_says_try_again(
    gateway: McpGateway, new_user: NewUser
) -> None:
    """Raised inside the MCP connection, so it arrives wrapped by the SDK's task group."""
    # Arrange
    george = await new_user("George")
    conversation = _conversation(RaisingClaude(API_DOWN), gateway, george)

    # Act
    reply = await conversation.reply_to(_hi())

    # Assert - nothing happened, so nothing to remember
    assert (reply, await conversation.history.messages(1)) == (EN.ai_trouble, [])


async def test_a_failure_after_a_change_says_what_was_already_done(
    gateway: McpGateway, new_user: NewUser
) -> None:
    """'Try again' alone would create the party twice."""
    # Arrange - the party is created, then Claude's API fails
    george = await new_user("George")
    claude = ScriptedClaude([calls("create_event", **NYE), fails(API_DOWN)])
    conversation = _conversation(claude, gateway, george)

    # Act
    reply = await conversation.reply_to(_hi())

    # Assert - told, and remembered for the next message
    expected = f"{EN.ai_trouble}\n\n{EN.already_done.format(done='create the event')}"
    with check:
        assert reply == expected
    with check:
        assert (await conversation.history.messages(1))[-1] == {
            "role": "assistant",
            "content": expected,
        }
    with check:
        assert await _my_event_titles(gateway, george) == ["New Year party"]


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

    # Act
    reply = await _conversation(ScriptedClaude([]), gateway, "etk_x").reply_to(_hi())

    # Assert
    assert reply == EN.planner_trouble


async def test_the_time_limit_cancels_through_the_mcp_connection_and_reports_the_change(
    gateway: McpGateway, new_user: NewUser
) -> None:
    """The cancel crosses the MCP client's task group and the gateway's unwrapping and must
    still arrive as a TimeoutError (guards against MCP SDK changes)."""
    # Arrange - the party is created, then Claude never answers
    george = await new_user("George")
    claude = ScriptedClaude([calls("create_event", **NYE), hangs()])
    conversation = _conversation(claude, gateway, george, answer_timeout=1.0)

    # Act
    reply = await conversation.reply_to(_hi())

    # Assert
    assert reply == f"{EN.too_slow}\n\n{EN.already_done.format(done='create the event')}"


@pytest.mark.parametrize("stop", ["max_tokens", "refusal"])
async def test_an_answer_cut_off_after_a_change_still_says_what_was_done(
    gateway: McpGateway, new_user: NewUser, stop: str
) -> None:
    """Cut off while writing the next tool call: no text, but the party exists."""
    # Arrange
    george = await new_user("George")
    claude = ScriptedClaude([calls("create_event", **NYE), lambda request: message(stop=stop)])
    conversation = _conversation(claude, gateway, george)

    # Act
    reply = await conversation.reply_to(_hi())

    # Assert - told, and remembered for the next message
    expected = f"{EN.empty}\n\n{EN.already_done.format(done='create the event')}"
    assert (reply, (await conversation.history.messages(1))[-1]["content"]) == (expected, expected)


async def test_a_normal_answer_after_a_change_has_no_extra_note(
    gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange
    george = await new_user("George")
    claude = ScriptedClaude([calls("create_event", **NYE), says("Party created!")])

    # Act
    reply = await _conversation(claude, gateway, george).reply_to(_hi())

    # Assert - Claude said it itself
    assert reply == "Party created!"


class LoseToolAnswers(httpx2.AsyncBaseTransport):
    """Passes every request to the real server, but for tools/call it drops the answer
    AFTER the server handled it - like a read timeout while waking a sleeping service."""

    def __init__(self, app: Starlette) -> None:
        self._inner = httpx2.ASGITransport(app=app)

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        body = await request.aread()
        response = await self._inner.handle_async_request(request)
        if b'"tools/call"' in body:
            await response.aread()  # the server has done the work and answered...
            raise httpx2.ReadTimeout("answer lost", request=request)  # ...we never hear it
        return response


async def test_a_lost_answer_after_the_server_saved_says_it_may_have_happened(
    mcp_app: Starlette, new_user: NewUser
) -> None:
    """Through the REAL MCP client: the error surfaces only after the connection closes,
    so only the in-flight mark (set before sending) can tell the person."""
    # Arrange
    george = await new_user("George")
    gateway = McpGateway(
        "http://127.0.0.1:8000/mcp",
        make_http=lambda headers: httpx2.AsyncClient(
            transport=LoseToolAnswers(mcp_app), base_url="http://127.0.0.1:8000", headers=headers
        ),
    )
    conversation = _conversation(ScriptedClaude([calls("create_event", **NYE)]), gateway, george)
    reader = McpGateway(
        "http://127.0.0.1:8000/mcp",
        make_http=lambda headers: httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=mcp_app),
            base_url="http://127.0.0.1:8000",
            headers=headers,
        ),
    )

    # Act
    reply = await conversation.reply_to(_hi())

    # Assert - the person is warned, and the party really exists
    with check:
        assert reply == f"{EN.planner_trouble}\n\n{EN.maybe_done.format(doing='create the event')}"
    with check:
        assert await _my_event_titles(reader, george) == ["New Year party"]


async def test_every_tool_that_changes_data_has_plain_words_in_every_language(
    gateway: McpGateway, new_user: NewUser
) -> None:
    """ "I had already done this: ..." must read well in Hebrew and Russian too. A new
    changing tool on the server fails this test until it gets its words."""
    # Arrange
    george = await new_user("George")

    # Act
    async with gateway.connect(george) as mcp:
        tools = await mcp.tools()

    # Assert - the server's changing tools and the bot's own music tools (S1)
    changing = ({tool.name for tool in tools} - read_only_names(tools)) | (
        MUSIC_TOOLS - MUSIC_READ_ONLY
    )
    with check:  # every changing tool has words
        assert changing - set(TOOL_WORDS) == set()
    with check:  # and no stale words for a tool that's gone or became read-only
        assert set(TOOL_WORDS) - changing == set()
    with check:
        assert all(set(words) == {"en", "he", "ru"} for words in TOOL_WORDS.values())


async def test_two_people_send_the_same_tools_and_system_prompt(
    gateway: McpGateway, new_user: NewUser
) -> None:
    """Tools + system prompt are the cached prefix: if they differed per person, every
    guest's first message would pay for the whole tool list again."""
    # Arrange
    george, zeruya = await new_user("George"), await new_user("Zeruya")
    claude = ScriptedClaude([says("Hi George!"), says("Hi Zeruya!")])
    agent = _agent(claude, gateway, bot_username="fonorist_eventer_bot")  # as in production

    # Act
    for token, name in ((george, "George"), (zeruya, "Zeruya")):
        await agent.answer(token=token, history=[], turn=_turn(name=name), progress=Progress())

    # Assert
    first, second = claude.requests
    with check:
        assert (first["tools"], first["system"]) == (second["tools"], second["system"])
    with check:
        assert "Zeruya" not in json.dumps([second["tools"], second["system"]])


async def test_the_next_message_repeats_the_earlier_ones_byte_for_byte(
    gateway: McpGateway, new_user: NewUser
) -> None:
    """The prompt cache matches on an exact prefix: if history rewrote the earlier user turn
    (e.g. dropped its note), every message would pay to cache the whole history again."""
    # Arrange
    george = await new_user("George")
    claude = ScriptedClaude([says("Hi George!"), says("Sure.")])
    conversation = _conversation(claude, gateway, george)
    await conversation.reply_to(Incoming(chat_id=1, user_id=1, text="hi"))

    # Act
    await conversation.reply_to(Incoming(chat_id=1, user_id=1, text="and now?"))

    # Assert - the first request's messages start the second request, note included
    first, second = (request["messages"] for request in claude.requests)
    with check:
        assert second[: len(first)] == first
    with check:
        assert second[len(first) :] == [
            {"role": "assistant", "content": "Hi George!"},
            _turn("and now?"),
        ]


async def test_claude_gets_the_bots_invite_link_format(
    gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange
    george = await new_user("George")
    claude = ScriptedClaude([says("Hi!")])
    agent = Agent(claude, gateway, model="claude-test", bot_username="fonorist_eventer_bot")

    # Act
    await agent.answer(token=george, history=[], turn=_turn(), progress=Progress())

    # Assert - and it stays one cached block
    [block] = claude.requests[0]["system"]
    assert (block["text"], block["cache_control"]) == (
        system_prompt("fonorist_eventer_bot"),
        {"type": "ephemeral"},
    )


# --- confirm-first tools (agent/policy.py) ----------------------------------------------


async def test_a_confirm_first_call_is_not_run_but_proposed(
    gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange - a real event; Claude asks for a money tool
    george = await new_user("George")
    event_id = await _create_event(gateway, george)
    claude = ScriptedClaude(
        [
            calls("add_expense", event_id=event_id, amount=120, description="Wine"),
            says("I'll add ₪120 for wine. Tap Confirm."),
        ]
    )

    # Act
    reply, progress = await _answer(_agent(claude, gateway), george, "I paid 120 for wine")

    # Assert - not run; Claude heard it waits; the wording call can't ask for more tools
    with check:
        assert progress.proposal == Proposal(
            (
                ProposedCall(
                    "add_expense", {"event_id": event_id, "amount": 120, "description": "Wine"}
                ),
            )
        )
    with check:
        assert last_tool_results(claude.requests[1])[0]["content"] == AWAITING_TAP
    with check:
        assert claude.requests[1]["tool_choice"] == {"type": "none"}
    with check:
        assert (reply.text, progress.tool_calls, progress.changes) == (
            "I'll add ₪120 for wine. Tap Confirm.",
            [],
            [],
        )
    with check:
        assert await _expense_count(gateway, george, event_id) == 0


async def test_several_actions_of_one_step_wait_under_one_button(
    gateway: McpGateway, new_user: NewUser
) -> None:
    """ "Steaks for 20 and cheese for 800": both, one tap (none run before it)."""
    # Arrange
    george = await new_user("George")
    event_id = await _create_event(gateway, george)
    claude = ScriptedClaude(
        [
            lambda request: message(
                tool_use("add_expense", event_id=event_id, amount=20),
                tool_use("add_expense", event_id=event_id, amount=800),
            ),
            says("Add both? Tap Confirm."),
        ]
    )

    # Act
    _, progress = await _answer(_agent(claude, gateway), george)

    # Assert
    with check:
        assert [r["content"] for r in last_tool_results(claude.requests[1])] == [AWAITING_TAP] * 2
    with check:
        assert progress.proposal is not None and [
            call.arguments["amount"] for call in progress.proposal.calls
        ] == [20, 800]
    with check:
        assert await _expense_count(gateway, george, event_id) == 0


async def test_more_than_a_button_holds_are_refused(gateway: McpGateway, new_user: NewUser) -> None:
    # Arrange - one more than fits
    george = await new_user("George")
    event_id = await _create_event(gateway, george)
    amounts = range(1, MAX_BATCH + 2)
    claude = ScriptedClaude(
        [
            lambda request: message(
                *(tool_use("add_expense", event_id=event_id, amount=n) for n in amounts)
            ),
            says("The first five - tap Confirm; send the last one after."),
        ]
    )

    # Act
    _, progress = await _answer(_agent(claude, gateway), george)

    # Assert - the last is refused, not run
    *waiting, refused = last_tool_results(claude.requests[1])
    with check:
        assert (refused["content"], refused["is_error"]) == (TOO_MANY, True)
    with check:
        assert progress.proposal is not None and len(progress.proposal.calls) == MAX_BATCH
    with check:
        assert len(waiting) == MAX_BATCH


async def _create_event(gateway: McpGateway, token: str) -> str:
    async with gateway.connect(token) as mcp:
        outcome = await mcp.call("create_event", {"title": "Party", "date": "2026-12-31"})
    return json.loads(outcome.text)["event"]["id"]


async def _expense_count(gateway: McpGateway, token: str, event_id: str) -> int:
    async with gateway.connect(token) as mcp:
        outcome = await mcp.call("list_expenses", {"event_id": event_id})
    return len(json.loads(outcome.text)["expenses"])


async def _event_with_dana(gateway: McpGateway, new_user: NewUser) -> tuple[str, str, str]:
    """(host token, event id, Dana's user id): Dana joined by invite."""
    host, dana = await new_user("George"), await new_user("Dana")
    event_id = await _create_event(gateway, host)
    async with gateway.connect(host) as mcp:
        code = json.loads((await mcp.call("create_invite", {"event_id": event_id})).text)["code"]
    async with gateway.connect(dana) as mcp:
        joined = await mcp.call("join_event", {"invite_code": code})
    assert not joined.is_error
    async with gateway.connect(host) as mcp:
        guests = json.loads((await mcp.call("list_guests", {"event_id": event_id})).text)
    dana_id = next(g["user_id"] for g in guests["guests"] if g["display_name"] == "Dana")
    return host, event_id, dana_id


async def test_the_name_comes_from_this_answers_own_lookup(
    gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange - Claude looks the guests up, then proposes removing Dana - from ANOTHER
    # event of the host's, where a lookup wouldn't find her: only this answer's own
    # results know the name
    host, event_id, dana_id = await _event_with_dana(gateway, new_user)
    other_event = await _create_event(gateway, host)
    claude = ScriptedClaude(
        [
            calls("list_guests", event_id=event_id),
            calls("remove_guest", event_id=other_event, user_id=dana_id),
            says("Remove Dana? Tap Confirm."),
        ]
    )

    # Act
    _, progress = await _answer(_agent(claude, gateway), host)

    # Assert
    assert progress.proposal is not None and dict(progress.proposal.names) == {dana_id: "Dana"}


async def test_a_name_not_in_the_answer_is_looked_up(
    gateway: McpGateway, new_user: NewUser
) -> None:
    """The id came from an earlier message (history): one read-only lookup finds it."""
    # Arrange
    host, event_id, dana_id = await _event_with_dana(gateway, new_user)
    claude = ScriptedClaude(
        [calls("remove_guest", event_id=event_id, user_id=dana_id), says("Remove Dana?")]
    )

    # Act
    _, progress = await _answer(_agent(claude, gateway), host)

    # Assert - found; the lookup isn't one of Claude's calls
    assert (
        progress.proposal is not None and dict(progress.proposal.names),
        progress.tool_calls,
    ) == (
        {dana_id: "Dana"},
        [],
    )


async def test_an_item_without_an_event_id_is_found_in_the_persons_events(
    gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange - delete_item names only the item
    host = await new_user("George")
    event_id = await _create_event(gateway, host)
    async with gateway.connect(host) as mcp:
        added = await mcp.call("add_item", {"event_id": event_id, "name": "Red wine"})
    item_id = json.loads(added.text)["item"]["id"]
    claude = ScriptedClaude([calls("delete_item", item_id=item_id), says("Delete the wine?")])

    # Act
    _, progress = await _answer(_agent(claude, gateway), host)

    # Assert
    assert progress.proposal is not None and dict(progress.proposal.names) == {item_id: "Red wine"}


async def test_an_id_nobody_knows_stays_unknown(gateway: McpGateway, new_user: NewUser) -> None:
    # Arrange
    host = await new_user("George")
    event_id = await _create_event(gateway, host)
    claude = ScriptedClaude(
        [calls("remove_guest", event_id=event_id, user_id="usr_nobody"), says("Remove them?")]
    )

    # Act
    _, progress = await _answer(_agent(claude, gateway), host)

    # Assert - unknown: the bot's line will warn (test_confirm_text)
    assert progress.proposal is not None and dict(progress.proposal.names) == {}
