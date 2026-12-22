"""Signing up and joining by invite link, against a REAL eventer-mcp and a real (temp)
bot database. Only Claude is scripted - and joining never needs Claude.

B2's done-check in code: two Telegram users act as two eventer users; the second joins
by link; the token is never in the logs, the database or anything sent to Claude.
Plus a test for each bug found in review: a made-up code must give no account, an old
"Yes" must not confirm a newer name, and a failed join must not lose the invite.
"""

import base64
import json
import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import anyio
import httpx2
import pytest
from pytest_check import check
from sqlalchemy import Engine, text
from sqlmodel import Session, select

from eventer_agent import actions as actions_module
from eventer_agent import front as front_module
from eventer_agent.accounts import DbAccounts
from eventer_agent.actions import DbActions
from eventer_agent.agent.conversation import Conversation
from eventer_agent.agent.loop import Agent
from eventer_agent.agent.prompts import user_turn
from eventer_agent.agent.texts import EN, HE, RU, Lang
from eventer_agent.crypto import TokenBox
from eventer_agent.db import AnswerCost, PendingAction, Person, make_engine
from eventer_agent.front import (
    DISPLAY_NAME_MAX,
    FORGET_BUTTON_SECONDS,
    FORGET_TAP_GRACE,
    JOIN_TURN_TEXT,
    Front,
    Reply,
    Visitor,
    _refusal,
    invite_code_in,
)
from eventer_agent.gateway.admin import AdminClient, AdminError
from eventer_agent.gateway.mcp_client import McpGateway, McpSession, ToolOutcome
from eventer_agent.history_store import DbHistory
from eventer_agent.hosting.new_event import DbDrafts
from eventer_agent.notices import Notice
from eventer_agent.usage import DbUsage
from tests.fakes import (
    NewUser,
    ScriptedClaude,
    calls,
    fails,
    last_result_json,
    message,
    says,
    tool_use,
)
from tests.fakes import text as text_block

pytestmark = pytest.mark.anyio

KEY = base64.urlsafe_b64encode(b"k" * 32).decode()
TODAY = date(2026, 12, 12)
OWNER, DANA, STRANGER = 1, 2, 3
NYE: dict[str, object] = {"title": "New Year party", "date": "2026-12-31"}
LOCAL = "http://127.0.0.1:8000/mcp"


@dataclass
class Desk:
    front: Front
    accounts: DbAccounts
    history: DbHistory
    claude: ScriptedClaude


def _desk(
    engine: Engine,
    admin: AdminClient,
    gateway: McpGateway,
    claude: ScriptedClaude | None = None,
    *,
    key: str = KEY,
    join_gateway: McpGateway | None = None,
    now: Callable[[], float] = time.time,
    daily_limit: int = 60,
    **front_options: Any,
) -> Desk:
    claude = claude or ScriptedClaude([])
    accounts = DbAccounts(engine, TokenBox(key))
    history = DbHistory(engine)
    agent = Agent(claude, gateway, model="claude-test")
    front = Front(
        accounts=accounts,
        history=history,
        conversation=Conversation(agent, history=history, today=lambda: TODAY),
        admin=admin,
        gateway=join_gateway or gateway,
        usage=DbUsage(engine, model="claude-test"),
        actions=DbActions(engine),
        owner_id=OWNER,
        daily_limit=daily_limit,
        today=lambda: TODAY,
        now=now,
        **{"drafts": DbDrafts(engine), **front_options},
    )
    return Desk(front, accounts, history, claude)


@pytest.fixture
def desk(agent_db: Engine, admin: AdminClient, gateway: McpGateway) -> Desk:
    return _desk(agent_db, admin, gateway)


def _visitor(user_id: int, name: str = "Dana", lang: Lang = "en") -> Visitor:
    return Visitor(chat_id=user_id, user_id=user_id, telegram_name=name, lang=lang, app_lang=lang)


async def _party_with_invite(gateway: McpGateway, host_token: str) -> tuple[str, str]:
    """(event id, invite code), made by the host through the real tools."""
    async with gateway.connect(host_token) as mcp:
        event = json.loads((await mcp.call("create_event", NYE)).text)["event"]
        invite = json.loads((await mcp.call("create_invite", {"event_id": event["id"]})).text)
    return event["id"], invite["code"]


async def _guests(gateway: McpGateway, host_token: str, event_id: str) -> dict[str, str]:
    """display name -> eventer user id."""
    async with gateway.connect(host_token) as mcp:
        guests = json.loads((await mcp.call("list_guests", {"event_id": event_id})).text)
    return {guest["display_name"]: guest["user_id"] for guest in guests["guests"]}


async def _sign_up(desk: Desk, user_id: int, name: str, code: str | None = None) -> Reply:
    """/start (with a code), then the Telegram-name button: no Yes needed."""
    await desk.front.on_start(_visitor(user_id, name), code)
    return await desk.front.on_text(_visitor(user_id, name), name)


# --- the owner ---------------------------------------------------------------------------


async def test_the_owner_signs_up_without_an_invite_and_can_create_an_event(
    desk: Desk, gateway: McpGateway
) -> None:
    # Act
    asked = await desk.front.on_start(_visitor(OWNER, "George"), None)
    welcomed = await desk.front.on_text(_visitor(OWNER, "George"), "George")

    # Assert - asked once (Telegram name as one tap), welcomed, and the account works
    with check:
        assert asked == Reply(EN.ask_name, suggest_name="George")
    with check:
        assert welcomed == Reply(EN.welcome_owner.format(name="George"), menu=True, host=True)
    account = await desk.accounts.account_for(OWNER)
    assert account is not None
    event_id, _ = await _party_with_invite(gateway, account.token)
    with check:
        assert list(await _guests(gateway, account.token, event_id)) == ["George"]


async def test_the_owner_writing_before_start_is_asked_for_a_name(desk: Desk) -> None:
    # Act
    reply = await desk.front.on_text(_visitor(OWNER, "George"), "hi")

    # Assert
    assert reply == Reply(EN.ask_name, suggest_name="George")


async def test_start_again_with_an_account_just_says_hello(desk: Desk) -> None:
    # Arrange
    await _sign_up(desk, OWNER, "George")

    # Act
    reply = await desk.front.on_start(_visitor(OWNER, "George"), None)

    # Assert - the owner's menu has 🎉 New event + 🔗 Invite (B4g)
    assert reply == Reply(EN.hello.format(name="George"), menu=True, host=True)


async def test_help_shows_the_menu_only_to_someone_with_an_account(desk: Desk) -> None:
    """Someone signing up would send a menu button's text as their name; a stranger's
    buttons would all say "open the invite link"."""
    # Arrange - Dana is asked for her name; George has an account
    await desk.front.on_start(_visitor(DANA), None)
    await _sign_up(desk, OWNER, "George")

    # Act
    signing_up = await desk.front.on_help(_visitor(DANA))
    stranger = await desk.front.on_help(_visitor(STRANGER))
    george = await desk.front.on_help(_visitor(OWNER, "George"))

    # Assert
    assert (signing_up, stranger, george) == (
        Reply(EN.help),
        Reply(EN.help),
        Reply(EN.help, menu=True, host=True),
    )


async def test_help_without_the_database_is_still_the_help(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange
    desk = _desk(agent_db, admin, gateway)
    agent_db.dispose()
    with agent_db.begin() as connection:
        connection.exec_driver_sql("DROP TABLE person")

    # Act
    reply = await desk.front.on_help(_visitor(OWNER))

    # Assert
    assert reply == Reply(EN.help)


async def test_a_stranger_without_an_invite_gets_no_account(desk: Desk) -> None:
    """Nobody but the owner may sign up without an invite: protects the API credit."""
    # Act
    started = await desk.front.on_start(_visitor(STRANGER), None)
    wrote = await desk.front.on_text(_visitor(STRANGER), "hi, let me in")

    # Assert
    not_open = Reply(EN.not_open.format(user_id=STRANGER))
    with check:
        assert (started, wrote) == (not_open, not_open)
    with check:
        assert await desk.accounts.signup_of(STRANGER) is None


async def test_a_sign_up_without_a_code_is_never_finished_for_someone_else(desk: Desk) -> None:
    """Only the owner signs up without an invite - checked again where the eventer user
    is created, not only where the sign-up starts (concurrent updates, B5)."""
    # Arrange - a sign-up row without a code for a non-owner (however it came about)
    await desk.accounts.start_signup(DANA, None)

    # Act
    reply = await desk.front.on_text(_visitor(DANA), "Dana")

    # Assert
    assert (reply, await desk.accounts.account_for(DANA)) == (
        Reply(EN.not_open.format(user_id=DANA)),
        None,
    )


# --- a guest joins by link ---------------------------------------------------------------


async def test_a_guest_joins_by_link_as_their_own_eventer_user(
    desk: Desk, gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange - the host's party and invite
    host = await new_user("George")
    event_id, code = await _party_with_invite(gateway, host)

    # Act - Dana opens t.me/<bot>?start=<code>, types another name, confirms it
    asked = await desk.front.on_start(_visitor(DANA), code)
    confirm = await desk.front.on_text(_visitor(DANA), "Dana K")
    assert confirm.confirm_name is not None
    joined = await desk.front.on_name_confirmed(_visitor(DANA), confirm.confirm_name)

    # Assert
    welcome = EN.joined.format(name="Dana K", title="New Year party")
    with check:
        assert asked == Reply(EN.ask_name, suggest_name="Dana")
    with check:
        assert confirm.text == EN.confirm_name.format(name="Dana K")
    with check:
        assert joined == Reply(welcome, menu=True)
    with check:  # the host sees her, under the name she chose
        assert list(await _guests(gateway, host, event_id)) == ["George", "Dana K"]
    with check:  # the welcome is in her history; the invite code isn't repeated there
        assert await desk.history.messages(DANA) == [
            user_turn(name="Dana K", today=TODAY, chat="private", text=JOIN_TURN_TEXT),
            {"role": "assistant", "content": welcome},
        ]


async def test_two_people_act_as_two_eventer_users(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway, new_user: NewUser
) -> None:
    """B2's ✅: each Telegram user's messages reach eventer-mcp as THEIR user."""
    # Arrange - George (owner) and Dana (by link) both ask "my events?"
    host = await new_user("Host")
    _, code = await _party_with_invite(gateway, host)
    steps = [calls("list_my_events"), says("ok"), calls("list_my_events"), says("ok")]
    desk = _desk(agent_db, admin, gateway, ScriptedClaude(steps))
    await _sign_up(desk, OWNER, "George")
    await _sign_up(desk, DANA, "Dana", code)

    # Act
    await desk.front.on_text(_visitor(OWNER, "George"), "my events?")
    await desk.front.on_text(_visitor(DANA), "my events?")

    # Assert - George has none yet; Dana is in the host's party
    def events(request: dict[str, Any]) -> list[str]:
        result = request["messages"][-1]["content"][0]["content"]
        return [event["title"] for event in json.loads(result)["events"]]

    requests = desk.claude.requests
    assert (events(requests[1]), events(requests[3])) == ([], ["New Year party"])


async def test_someone_with_an_account_joins_another_event_at_once(
    desk: Desk, gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange - Dana already has an account
    host = await new_user("Host")
    _, first_code = await _party_with_invite(gateway, host)
    await _sign_up(desk, DANA, "Dana", first_code)
    second_id, second_code = await _party_with_invite(gateway, host)

    # Act - no name question this time
    reply = await desk.front.on_start(_visitor(DANA), second_code)

    # Assert
    with check:
        assert reply == Reply(EN.joined_more.format(name="Dana", title="New Year party"), menu=True)
    with check:
        assert list(await _guests(gateway, host, second_id)) == ["Host", "Dana"]


async def test_opening_a_link_again_just_says_already_in(
    desk: Desk, gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange
    _, code = await _party_with_invite(gateway, await new_user("Host"))
    await _sign_up(desk, DANA, "Dana", code)
    turns_before = len(await desk.history.messages(DANA))

    # Act
    reply = await desk.front.on_start(_visitor(DANA), code)

    # Assert - no second food question, no duplicate history turn
    assert (reply, len(await desk.history.messages(DANA))) == (
        Reply(EN.already_joined.format(title="New Year party"), menu=True),
        turns_before,
    )


async def test_the_messages_are_in_the_persons_language(
    desk: Desk, gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange
    _, code = await _party_with_invite(gateway, await new_user("Host"))

    # Act
    asked = await desk.front.on_start(_visitor(DANA, lang="he"), code)
    confirm = await desk.front.on_text(_visitor(DANA, lang="he"), "דנה")
    joined = await desk.front.on_name_confirmed(
        _visitor(DANA, lang="he"), confirm.confirm_name or 0
    )

    # Assert
    assert (asked.text, confirm.text, joined.text) == (
        HE.ask_name,
        HE.confirm_name.format(name="דנה"),
        HE.joined.format(name="דנה", title="New Year party"),
    )


async def test_a_name_in_latin_letters_doesnt_switch_the_language(
    desk: Desk, gateway: McpGateway, new_user: NewUser
) -> None:
    """Found in the Telegram check: Nina (app in Russian) typed "Nina" and got the welcome
    in English. A name is no sign of the language its owner reads."""
    # Arrange
    _, code = await _party_with_invite(gateway, await new_user("George"))
    await desk.front.on_start(_visitor(DANA, "Nina", lang="ru"), code)
    liza = Visitor(chat_id=DANA, user_id=DANA, telegram_name="Nina", lang="en", app_lang="ru")

    # Act
    reply = await desk.front.on_text(liza, "Nina")

    # Assert
    assert reply.text == RU.joined.format(name="Nina", title="New Year party")


# --- review bug 1: a made-up code gives no account -----------------------------------------


async def test_a_made_up_code_gives_no_account(desk: Desk) -> None:
    """Otherwise any stranger reaches Claude (and the API credit) with /start x."""
    # Act
    refused = await _sign_up(desk, STRANGER, "Eve", "WRONG123")
    then = await desk.front.on_text(_visitor(STRANGER, "Eve"), "create an event for me")

    # Assert - told so, no account, and the next message never reaches Claude
    with check:
        assert refused == Reply(EN.bad_invite, remove_keyboard=True)
    with check:
        assert await desk.accounts.account_for(STRANGER) is None
    with check:
        assert then == Reply(EN.not_open.format(user_id=STRANGER))
    with check:
        assert desk.claude.requests == []


async def test_a_malformed_code_creates_nothing_at_all(desk: Desk) -> None:
    """Not even a sign-up row, so no eventer user can be created for junk links."""
    # Act
    started = await desk.front.on_start(_visitor(STRANGER, "Eve"), "not-a-code!")
    then = await desk.front.on_text(_visitor(STRANGER, "Eve"), "Eve")

    # Assert
    assert (started, await desk.accounts.signup_of(STRANGER), then) == (
        Reply(EN.bad_invite, remove_keyboard=True),
        None,
        Reply(EN.not_open.format(user_id=STRANGER)),
    )


async def test_after_a_refused_code_a_real_link_joins_without_asking_the_name_again(
    desk: Desk, gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange - a wrong code first
    host = await new_user("Host")
    event_id, code = await _party_with_invite(gateway, host)
    await _sign_up(desk, DANA, "Dana", "WRONG123")
    first_user = (await desk.accounts.signup_of(DANA)).eventer_user_id  # type: ignore[union-attr]

    # Act
    reply = await desk.front.on_start(_visitor(DANA), code)

    # Assert - joined with the SAME eventer user (retries never pile up users)
    with check:
        assert reply == Reply(EN.joined.format(name="Dana", title="New Year party"), menu=True)
    with check:
        assert (await _guests(gateway, host, event_id))["Dana"] == first_user


# --- review bug 2: an old "Yes" can't confirm a newer name ---------------------------------


async def test_an_old_yes_doesnt_confirm_a_newer_name(desk: Desk) -> None:
    # Arrange - "Dana" asked, then "Hi there" typed
    await desk.front.on_start(_visitor(OWNER, "George"), None)
    first = await desk.front.on_text(_visitor(OWNER, "George"), "Dana")
    second = await desk.front.on_text(_visitor(OWNER, "George"), "Hi there")

    # Act - Yes under the FIRST question
    old_yes = await desk.front.on_name_confirmed(_visitor(OWNER, "George"), first.confirm_name or 0)

    # Assert - nothing saved; the newest question still works
    with check:
        assert (old_yes, await desk.accounts.account_for(OWNER)) == (Reply(EN.old_button), None)
    new_yes = await desk.front.on_name_confirmed(
        _visitor(OWNER, "George"), second.confirm_name or 0
    )
    with check:
        assert new_yes.text == EN.welcome_owner.format(name="Hi there")


async def test_change_asks_again_and_disables_the_old_yes(desk: Desk) -> None:
    # Arrange
    await desk.front.on_start(_visitor(OWNER, "George"), None)
    asked = await desk.front.on_text(_visitor(OWNER, "George"), "hi")

    # Act
    changed = await desk.front.on_name_change(_visitor(OWNER, "George"))
    old_yes = await desk.front.on_name_confirmed(_visitor(OWNER, "George"), asked.confirm_name or 0)
    retyped = await desk.front.on_text(_visitor(OWNER, "George"), "Georgy")
    welcomed = await desk.front.on_name_confirmed(
        _visitor(OWNER, "George"), retyped.confirm_name or 0
    )

    # Assert
    with check:
        assert changed == Reply(EN.ask_name_short, suggest_name="George")
    with check:
        assert old_yes == Reply(EN.old_button)
    with check:
        assert welcomed == Reply(EN.welcome_owner.format(name="Georgy"), menu=True, host=True)


async def test_a_typed_name_is_not_saved_until_yes(desk: Desk) -> None:
    """The name is set once: "hi" must not become someone's name by accident."""
    # Arrange
    await desk.front.on_start(_visitor(OWNER, "George"), None)

    # Act
    reply = await desk.front.on_text(_visitor(OWNER, "George"), "hi")

    # Assert - asked, nothing created yet
    with check:
        assert (reply.text, reply.confirm_name is not None) == (
            EN.confirm_name.format(name="hi"),
            True,
        )
    with check:
        assert await desk.accounts.account_for(OWNER) is None


async def test_yes_tapped_twice_doesnt_sign_up_twice(desk: Desk) -> None:
    # Arrange
    await desk.front.on_start(_visitor(OWNER, "George"), None)
    asked = await desk.front.on_text(_visitor(OWNER, "George"), "Georgy")
    await desk.front.on_name_confirmed(_visitor(OWNER, "George"), asked.confirm_name or 0)

    # Act
    again = await desk.front.on_name_confirmed(_visitor(OWNER, "George"), asked.confirm_name or 0)

    # Assert
    assert again == Reply(EN.hello.format(name="Georgy"), menu=True, host=True)


async def test_yes_or_change_without_a_sign_up_is_an_old_button(desk: Desk) -> None:
    with check:
        assert await desk.front.on_name_confirmed(_visitor(DANA), 1) == Reply(EN.old_button)
    with check:
        assert await desk.front.on_name_change(_visitor(DANA)) == Reply(EN.old_button)


@pytest.mark.parametrize(
    "bad_name",
    ["/help", "   ", "x" * (DISPLAY_NAME_MAX + 1), "Create a party on Dec 31", RU.menu_list],
    ids=["command", "blank", "long", "sentence", "menu button"],
)
async def test_a_name_that_cant_be_used_is_asked_again(desk: Desk, bad_name: str) -> None:
    # Arrange
    await desk.front.on_start(_visitor(OWNER, "George"), None)

    # Act
    again = await desk.front.on_text(_visitor(OWNER, "George"), bad_name)
    then = await desk.front.on_text(_visitor(OWNER, "George"), "George")

    # Assert - nothing created for the bad one; the next try works
    with check:
        assert again == Reply(EN.name_again.format(max=DISPLAY_NAME_MAX), suggest_name="George")
    with check:
        assert then.text == EN.welcome_owner.format(name="George")


# --- review bug 3: a failed join keeps the invite --------------------------------------------


class AsleepOnce(McpGateway):
    """eventer-mcp unreachable for the first connection, then fine."""

    def __init__(self, real: McpGateway) -> None:
        self._real = real
        self.failures_left = 1

    @asynccontextmanager
    async def connect(self, token: str) -> AsyncIterator[McpSession]:
        if self.failures_left:
            self.failures_left -= 1
            raise httpx2.ConnectError("refused")
        async with self._real.connect(token) as session:
            yield session


async def test_a_join_that_fails_is_tried_again_with_the_next_message(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange - the server is asleep exactly when Dana's join is sent
    host = await new_user("Host")
    event_id, code = await _party_with_invite(gateway, host)
    desk = _desk(agent_db, admin, gateway, join_gateway=AsleepOnce(gateway))

    # Act
    failed = await _sign_up(desk, DANA, "Dana", code)
    retried = await desk.front.on_text(_visitor(DANA), "hello?")

    # Assert - "try again", and any next message finishes the join (nothing goes to Claude)
    with check:
        assert failed == Reply(EN.planner_trouble)
    with check:
        assert retried == Reply(EN.joined.format(name="Dana", title="New Year party"), menu=True)
    with check:
        assert "Dana" in await _guests(gateway, host, event_id)
    with check:
        assert desk.claude.requests == []


# --- refused joins say why -------------------------------------------------------------------


async def test_someone_the_host_removed_is_told_so(
    desk: Desk, gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange - Dana joined, then the host removed her
    host = await new_user("Host")
    event_id, code = await _party_with_invite(gateway, host)
    await _sign_up(desk, DANA, "Dana", code)
    dana_id = (await _guests(gateway, host, event_id))["Dana"]
    async with gateway.connect(host) as mcp:
        removed = await mcp.call("remove_guest", {"event_id": event_id, "user_id": dana_id})
    assert not removed.is_error

    # Act
    reply = await desk.front.on_start(_visitor(DANA), code)

    # Assert
    assert reply == Reply(EN.invite_removed, remove_keyboard=True)


async def test_too_many_wrong_codes_says_wait(
    desk: Desk, gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange - an account, then 10 wrong codes (eventer-mcp allows 10 an hour)
    _, code = await _party_with_invite(gateway, await new_user("Host"))
    await _sign_up(desk, DANA, "Dana", code)
    for n in range(10):
        await desk.front.on_start(_visitor(DANA), f"WRONG{n:03d}")

    # Act
    reply = await desk.front.on_start(_visitor(DANA), "WRONG999")

    # Assert
    assert reply == Reply(EN.invite_too_many, remove_keyboard=True)


# --- failures --------------------------------------------------------------------------------


def _admin_answering(status: int) -> AdminClient:
    def answer(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status, json={"error": "x"})

    return AdminClient(
        LOCAL,
        "k" * 40,
        make_http=lambda headers: httpx2.AsyncClient(transport=httpx2.MockTransport(answer)),
    )


def _admin_unreachable() -> AdminClient:
    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    return AdminClient(
        LOCAL,
        "k" * 40,
        make_http=lambda headers: httpx2.AsyncClient(transport=httpx2.MockTransport(refuse)),
    )


@pytest.mark.parametrize(
    ("admin_kind", "expected"),
    [
        ("unreachable", EN.planner_trouble),
        ("503", EN.planner_trouble),  # struggling server: try again later
        ("429", EN.planner_trouble),
        ("401", EN.our_bug),  # a wrong admin key: our setup, not the guest's fault
    ],
)
async def test_an_admin_failure_keeps_the_sign_up_open(
    agent_db: Engine, gateway: McpGateway, admin_kind: str, expected: str
) -> None:
    # Arrange
    admin = (
        _admin_unreachable() if admin_kind == "unreachable" else _admin_answering(int(admin_kind))
    )
    desk = _desk(agent_db, admin, gateway)

    # Act
    reply = await _sign_up(desk, OWNER, "George")

    # Assert - sending the name again later still works
    with check:
        assert reply == Reply(expected)
    with check:
        assert await desk.accounts.signup_of(OWNER) is not None
    with check:
        assert await desk.accounts.account_for(OWNER) is None


async def test_a_name_the_server_refuses_is_asked_again(
    agent_db: Engine, gateway: McpGateway
) -> None:
    # Arrange - eventer-mcp answers 400 (it didn't accept the name)
    desk = _desk(agent_db, _admin_answering(400), gateway)

    # Act
    reply = await _sign_up(desk, OWNER, "George")

    # Assert
    assert (reply.text, await desk.accounts.signup_of(OWNER) is not None) == (
        EN.name_again.format(max=DISPLAY_NAME_MAX),
        True,
    )


async def test_a_wrong_encryption_key_still_gets_an_answer(
    desk: Desk, agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """E.g. production started with a new key: the stored tokens can't be read."""
    # Arrange
    await _sign_up(desk, OWNER, "George")
    broken = _desk(agent_db, admin, gateway, key=base64.urlsafe_b64encode(b"o" * 32).decode())

    # Act
    reply = await broken.front.on_text(_visitor(OWNER, "George"), "hi")

    # Assert
    assert reply == Reply(EN.our_bug)


@pytest.mark.parametrize("step", ["start", "text", "yes", "change", "forget"])
async def test_a_broken_database_still_gets_an_answer(
    tmp_path: Path, admin: AdminClient, gateway: McpGateway, step: str
) -> None:
    # Arrange - the tables were never created
    desk = _desk(make_engine(f"sqlite:///{tmp_path / 'empty.db'}"), admin, gateway)
    george = _visitor(OWNER, "George")

    # Act
    if step == "start":
        reply = await desk.front.on_start(george, None)
    elif step == "text":
        reply = await desk.front.on_text(george, "hi")
    elif step == "yes":
        reply = await desk.front.on_name_confirmed(george, 1)
    elif step == "change":
        reply = await desk.front.on_name_change(george)
    else:
        reply = await desk.front.on_forget_confirmed(george, int(time.time()))

    # Assert
    assert reply == Reply(EN.our_bug)


def test_an_admin_error_knows_server_trouble_from_our_mistakes() -> None:
    assert [AdminError(status).server_trouble for status in (400, 401, 404, 429, 500, 503)] == [
        False,
        False,
        False,
        True,
        True,
        True,
    ]


# --- /forget and /reset ----------------------------------------------------------------------


async def test_forget_deletes_the_account_and_the_messages(
    desk: Desk, gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange
    _, code = await _party_with_invite(gateway, await new_user("Host"))
    await _sign_up(desk, DANA, "Dana", code)
    asked = desk.front.on_forget(_visitor(DANA))

    # Act
    reply = await desk.front.on_forget_confirmed(_visitor(DANA), asked.confirm_forget or 0)
    afterwards = await desk.front.on_text(_visitor(DANA), "hi")

    # Assert - gone here; to come back she needs a new link
    with check:
        assert (asked.text, reply) == (EN.forget_ask, Reply(EN.forgotten, remove_keyboard=True))
    with check:
        assert await desk.history.messages(DANA) == []
    with check:
        assert afterwards == Reply(EN.not_open.format(user_id=DANA))


async def test_an_old_forget_button_does_nothing(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange - asked, then the button sat there for longer than allowed
    clock = [1_797_000_000.0]
    desk = _desk(agent_db, admin, gateway, now=lambda: clock[0])
    await _sign_up(desk, OWNER, "George")
    asked = desk.front.on_forget(_visitor(OWNER, "George"))
    clock[0] += FORGET_BUTTON_SECONDS + FORGET_TAP_GRACE + 1

    # Act
    reply = await desk.front.on_forget_confirmed(
        _visitor(OWNER, "George"), asked.confirm_forget or 0
    )

    # Assert
    assert (reply, await desk.accounts.account_for(OWNER) is not None) == (
        Reply(EN.forget_expired),
        True,
    )


async def test_reset_forgets_the_chat_but_keeps_the_account(
    desk: Desk, gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange - joining left a welcome turn in Dana's history
    _, code = await _party_with_invite(gateway, await new_user("Host"))
    await _sign_up(desk, DANA, "Dana", code)

    # Act
    await desk.front.reset(DANA)

    # Assert
    assert (await desk.history.messages(DANA), await desk.accounts.account_for(DANA) is None) == (
        [],
        False,
    )


# --- secrets ---------------------------------------------------------------------------------


async def test_the_token_is_never_in_the_logs_the_database_or_sent_to_claude(
    agent_db: Engine,
    admin: AdminClient,
    gateway: McpGateway,
    new_user: NewUser,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Arrange
    _, code = await _party_with_invite(gateway, await new_user("Host"))
    desk = _desk(agent_db, admin, gateway, ScriptedClaude([calls("list_my_events"), says("ok")]))

    # Act - sign up, join, one message to Claude
    with caplog.at_level(logging.DEBUG):
        await _sign_up(desk, DANA, "Dana", code)
        await desk.front.on_text(_visitor(DANA), "my events?")

    # Assert
    account = await desk.accounts.account_for(DANA)
    assert account is not None
    with Session(agent_db) as session:
        stored = session.exec(select(Person)).one()
        dump = "\n".join(
            str(row)
            for table in ("person", "signup", "turn")
            for row in session.execute(text(f"SELECT * FROM {table}"))  # noqa: S608 - fixed names
        )
    ours = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("eventer_agent"))
    with check:  # stored encrypted, and it decrypts to the real token
        assert TokenBox(KEY).unlock(stored.token_encrypted) == account.token
    with check:
        assert account.token not in dump and code not in dump  # nor the invite code
    with check:
        assert account.token not in ours and "Dana" not in ours  # ids only, no names
    with check:
        assert account.token not in json.dumps(desk.claude.requests, default=str)


def test_the_admin_client_never_shows_its_key() -> None:
    assert "k" * 40 not in repr(AdminClient(LOCAL, "k" * 40))


# --- re-review bug: a server hiccup during a join isn't a bad code ---------------------------


class HiccupOnce(McpGateway):
    """eventer-mcp answers the first join_event with a generic tool error (a lost database
    connection, a race's "try again"), then works."""

    def __init__(self, real: McpGateway) -> None:
        self._real = real
        self.hiccups_left = 1

    @asynccontextmanager
    async def connect(self, token: str) -> AsyncIterator[Any]:
        if self.hiccups_left:
            self.hiccups_left -= 1
            yield _FailingSession()
            return
        async with self._real.connect(token) as session:
            yield session


class _FailingSession:
    async def call(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        return ToolOutcome("Error executing tool join_event: database is locked", True)


async def test_a_server_hiccup_during_the_first_join_keeps_the_invite(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange
    host = await new_user("Host")
    event_id, code = await _party_with_invite(gateway, host)
    desk = _desk(agent_db, admin, gateway, join_gateway=HiccupOnce(gateway))

    # Act
    hiccup = await _sign_up(desk, DANA, "Dana", code)
    kept = await desk.accounts.signup_of(DANA)
    retried = await desk.front.on_text(_visitor(DANA), "hello?")

    # Assert - "try again" (not "ask the host"), the code kept, the next message joins
    with check:
        assert hiccup == Reply(EN.planner_trouble)
    with check:
        assert kept is not None and kept.invite_code == code
    with check:
        assert retried == Reply(EN.joined.format(name="Dana", title="New Year party"), menu=True)
    with check:
        assert "Dana" in await _guests(gateway, host, event_id)


async def test_a_server_hiccup_when_joining_another_event_says_try_again(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange - Dana has an account; then the server hiccups on her second link
    host = await new_user("Host")
    _, first = await _party_with_invite(gateway, host)
    flaky = HiccupOnce(gateway)
    flaky.hiccups_left = 0
    desk = _desk(agent_db, admin, gateway, join_gateway=flaky)
    await _sign_up(desk, DANA, "Dana", first)
    _, second = await _party_with_invite(gateway, host)
    flaky.hiccups_left = 1

    # Act
    reply = await desk.front.on_start(_visitor(DANA), second)

    # Assert
    assert reply == Reply(EN.planner_trouble)


async def test_a_used_up_code_is_a_bad_invite(
    desk: Desk, gateway: McpGateway, new_user: NewUser
) -> None:
    """Pins eventer-mcp's "used up" text (REFUSALS) against the real server."""
    # Arrange - a one-use invite, used by George
    host = await new_user("Host")
    async with gateway.connect(host) as mcp:
        event = json.loads((await mcp.call("create_event", NYE)).text)["event"]
        invite = json.loads(
            (await mcp.call("create_invite", {"event_id": event["id"], "max_uses": 1})).text
        )
    await _sign_up(desk, OWNER, "George", invite["code"])

    # Act
    reply = await _sign_up(desk, DANA, "Dana", invite["code"])

    # Assert - a real refusal: the invite is dropped, the eventer user kept
    signup = await desk.accounts.signup_of(DANA)
    assert (reply, signup.invite_code if signup else "gone") == (
        Reply(EN.bad_invite, remove_keyboard=True),
        None,
    )


@pytest.mark.parametrize(
    ("server_text", "outcome"),
    [
        (
            "Too many wrong invite codes. Try again in 5 minute(s), and check the code "
            "with the host first.",
            "too_many",
        ),
        ("The host removed you from this event, so you can't rejoin it.", "removed"),
        ("Invite code 'X7K2P9AB' isn't valid. Check the code with the host.", "bad"),
        ("This invite code has expired. Ask the host for a new one.", "bad"),
        ("This invite code has been used up. Ask the host for a new one.", "bad"),
        ("Another request changed this at the same time. Please try again.", "trouble"),
        (
            "Error executing tool join_event: (psycopg.OperationalError) SSL connection closed",
            "trouble",
        ),
        ("", "trouble"),
    ],
    ids=["too_many", "removed", "unknown", "expired", "used_up", "race", "db_lost", "empty"],
)
def test_only_known_refusals_count_as_refusals(server_text: str, outcome: str) -> None:
    assert _refusal(server_text) == outcome


async def test_someone_with_an_account_opening_a_junk_link_is_told_it_didnt_work(
    desk: Desk,
) -> None:
    # Arrange
    await _sign_up(desk, OWNER, "George")

    # Act
    reply = await desk.front.on_start(_visitor(OWNER, "George"), "not-a-code!")

    # Assert
    assert reply == Reply(EN.bad_invite, remove_keyboard=True)


# --- B2b: an invite code typed into the chat -------------------------------------------------


@pytest.mark.parametrize(
    "message",
    ["{code}", "Код приглашения: {code}", "my code is {code} thanks"],
    ids=["alone", "russian_sentence", "english_sentence"],
)
async def test_a_typed_invite_code_works_like_the_link(
    desk: Desk, gateway: McpGateway, new_user: NewUser, message: str
) -> None:
    """Found in the Telegram check: a guest typed the code Claude gave and was refused."""
    # Arrange
    host = await new_user("Host")
    event_id, code = await _party_with_invite(gateway, host)

    # Act
    asked = await desk.front.on_text(_visitor(DANA, lang="ru"), message.format(code=code))
    joined = await desk.front.on_text(_visitor(DANA, lang="ru"), "Dana")

    # Assert
    with check:
        assert asked == Reply(RU.ask_name, suggest_name="Dana")
    with check:
        assert joined.text == RU.joined.format(name="Dana", title="New Year party")
    with check:
        assert "Dana" in await _guests(gateway, host, event_id)


@pytest.mark.parametrize("name", ["MARGARET", "ALEXANDR"])
async def test_an_all_caps_name_is_a_name_and_keeps_the_invite(
    desk: Desk, gateway: McpGateway, new_user: NewUser, name: str
) -> None:
    """Review finding: while a name is asked for, an all-caps name looks like a code; it
    once replaced the guest's working invite, so the join then failed."""
    # Arrange - a real link opened
    host = await new_user("Host")
    event_id, code = await _party_with_invite(gateway, host)
    await desk.front.on_start(_visitor(DANA), code)

    # Act
    asked = await desk.front.on_text(_visitor(DANA), name)
    joined = await desk.front.on_name_confirmed(_visitor(DANA), asked.confirm_name or 0)

    # Assert - confirmed as a name, joined with the real code
    with check:
        assert asked.text == EN.confirm_name.format(name=name)
    with check:
        assert joined.text == EN.joined.format(name=name, title="New Year party")
    with check:
        assert name in await _guests(gateway, host, event_id)


async def test_the_owners_all_caps_name_is_a_name_too(desk: Desk) -> None:
    # Arrange
    await desk.front.on_start(_visitor(OWNER, "George"), None)

    # Act
    asked = await desk.front.on_text(_visitor(OWNER, "George"), "GEORGE22")

    # Assert
    assert asked.text == EN.confirm_name.format(name="GEORGE22")


async def test_a_typed_code_after_a_refused_one_joins_with_the_kept_eventer_user(
    desk: Desk, gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange - signed up with a wrong code: the eventer user waits for a working one
    host = await new_user("Host")
    event_id, code = await _party_with_invite(gateway, host)
    await _sign_up(desk, DANA, "Dana", "WRONG123")

    # Act
    reply = await desk.front.on_text(_visitor(DANA), f"here: {code}")

    # Assert - no name question, straight in
    assert reply == Reply(EN.joined.format(name="Dana", title="New Year party"), menu=True)


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("Y2SX25KC", "Y2SX25KC"),
        ("Y2SX-25KC", "Y2SX25KC"),  # eventer-mcp accepts these forms too
        (" Y2SX 25KC ", "Y2SX25KC"),  # the spaced form only as the whole message
        ("code: Y2SX 25KC", None),
        ("BEST DAYS ahead", None),  # two capital words aren't a code
        ("code: Y2SX-25KC", "Y2SX25KC"),
        ("Y2SX--25KC", None),
        ("Код приглашения: 5555VC2P!", "5555VC2P"),
        ("BIRTHDAY", None),  # a capitalised word: has an I (not in the code alphabet)
        ("TOMORROW", None),  # O isn't either
        ("y2sx25kc", None),  # the bot prints codes in capitals
        ("Y2SX25KCX", None),  # 9 characters
        ("call 05012345", None),  # 0 and 1 aren't in the alphabet
        ("hi", None),
    ],
)
def test_an_invite_code_is_found_in_a_message(text: str, found: str | None) -> None:
    assert invite_code_in(text) == found


async def test_someone_with_an_account_typing_a_code_talks_to_claude(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """With an account, the message is for Claude (it has join_event as a tool)."""
    # Arrange
    desk = _desk(agent_db, admin, gateway, ScriptedClaude([says("Let me join that for you.")]))
    await _sign_up(desk, OWNER, "George")

    # Act
    reply = await desk.front.on_text(_visitor(OWNER, "George"), "join Y2SX25KC")

    # Assert
    assert (reply, len(desk.claude.requests)) == (Reply("Let me join that for you."), 1)


# --- 📤 Share under an invite link (George, 2026-12-22) ------------------------------------

BOT_NAME = "eventer_bot"


def _share_of(code: str) -> str:
    return (
        f"https://t.me/share/url?url=https%3A%2F%2Ft.me%2F{BOT_NAME}%3Fstart%3D{code}"
        "&text=Join%20the%20party%21%20Tap%20the%20link%20to%20sign%20up%20in%20the%20bot"
        "%20%F0%9F%8E%89"
    )


async def _asks_for_an_invite(
    desk: Desk, gateway: McpGateway, answer: Callable[[str], str], *, invite: bool = True
) -> tuple[Reply, str]:
    """The owner asks for a link; Claude calls the REAL create_invite (or not), then answers
    with `answer(code)`. Returns the reply and the code eventer-mcp made ("" if none)."""
    _, event_id = await _owner_with_event(desk, gateway)
    made: list[str] = []

    def answering(request: dict[str, Any]) -> Any:
        if invite:
            made.append(last_result_json(request)["code"])
        return message(text_block(answer(made[0] if made else "X7K2P9AB")))

    first = [calls("create_invite", event_id=event_id)] if invite else []
    desk.claude.steps = [*desk.claude.steps, *first, answering]
    reply = await desk.front.on_text(_visitor(OWNER, "George"), "invite link")
    return reply, made[0] if made else ""


async def test_a_new_invite_link_gets_a_share_button(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange - the bot's name in another letter case in Claude's words
    desk = _desk(agent_db, admin, gateway, bot_username=BOT_NAME)

    # Act
    reply, code = await _asks_for_an_invite(
        desk, gateway, lambda code: f"Here: https://t.me/Eventer_Bot?start={code}"
    )

    # Assert - Telegram's share page with the code eventer-mcp made
    assert reply.link_button == ("📤 Share invite", _share_of(code))


@pytest.mark.parametrize(
    ("answer", "invite", "username"),
    [
        (lambda code: "Done, the link is above.", True, BOT_NAME),  # no link in the words
        (lambda code: f"https://t.me/{BOT_NAME}?start=QQQQ2222", True, BOT_NAME),  # mistyped
        (lambda code: f"https://t.me/{BOT_NAME}?start={code}", False, BOT_NAME),  # an old link
        (lambda code: f"https://t.me/other_bot?start={code}", True, BOT_NAME),  # not ours
        (lambda code: f"https://t.me/{BOT_NAME}?start={code}", True, None),  # name unknown
    ],
    ids=["no link", "not the tool's code", "no invite made now", "another bot", "no username"],
)
async def test_no_share_button_without_a_link_the_bot_made(
    agent_db: Engine,
    admin: AdminClient,
    gateway: McpGateway,
    answer: Callable[[str], str],
    invite: bool,
    username: str | None,
) -> None:
    """Review: the bot's own button comes from what the bot knows (the code create_invite
    made in this answer), never from Claude's words alone - a link inside a guest's list
    item, or a mistyped code, must not get an official "📤 Share invite"."""
    # Arrange
    desk = _desk(agent_db, admin, gateway, bot_username=username)

    # Act
    reply, _ = await _asks_for_an_invite(desk, gateway, answer, invite=invite)

    # Assert
    assert reply.link_button is None


async def test_the_same_link_twice_still_gets_the_button(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange
    desk = _desk(agent_db, admin, gateway, bot_username=BOT_NAME)
    link = f"https://t.me/{BOT_NAME}?start="

    # Act
    reply, code = await _asks_for_an_invite(
        desk, gateway, lambda code: f"{link}{code}\n(again: {link}{code.lower()})"
    )

    # Assert - one code, even in two letter cases
    assert reply.link_button == ("📤 Share invite", _share_of(code))


def test_every_code_eventer_mcp_makes_is_found() -> None:
    """The code alphabet is copied from eventer-mcp: catch a change on its side."""
    from eventer_mcp.ids import new_invite_code

    codes = [new_invite_code() for _ in range(200)]
    assert [code for code in codes if invite_code_in(f"here: {code}") != code] == []


# --- the daily limit and the cost rows (usage.py) ----------------------------------------


def _costs(engine: Engine) -> list[AnswerCost]:
    with Session(engine) as session:
        return list(session.exec(select(AnswerCost).order_by(AnswerCost.id)))  # type: ignore[arg-type]


async def test_a_guest_over_the_daily_limit_is_told_so_and_claude_is_not_asked(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange - a limit of 2; Dana joined by link (joining never counts)
    claude = ScriptedClaude([says("One."), says("Two.")])
    desk = _desk(agent_db, admin, gateway, claude, daily_limit=2)
    _, code = await _party_with_invite(gateway, await new_user("Host"))
    await _sign_up(desk, DANA, "Dana", code)

    # Act
    replies = [await desk.front.on_text(_visitor(DANA), f"message {n}") for n in (1, 2, 3)]

    # Assert - the third is refused in her language, before Claude
    with check:
        assert replies == [Reply("One."), Reply("Two."), Reply(EN.daily_limit.format(limit="2"))]
    with check:
        assert (len(claude.requests), len(_costs(agent_db))) == (2, 2)


async def test_the_owner_has_no_daily_limit_but_is_counted(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange
    claude = ScriptedClaude([says("One."), says("Two.")])
    desk = _desk(agent_db, admin, gateway, claude, daily_limit=1)
    await _sign_up(desk, OWNER, "George")

    # Act
    replies = [await desk.front.on_text(_visitor(OWNER, "George"), "hi") for _ in range(2)]

    # Assert
    assert (replies, len(_costs(agent_db))) == ([Reply("One."), Reply("Two.")], 2)


async def test_an_answers_tokens_are_recorded(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange - one tool call, then the answer: two Claude calls (the fake's usage each:
    # 100 in, 20 out, 80 read from the cache)
    claude = ScriptedClaude([calls("list_my_events"), says("No events yet.")])
    desk = _desk(agent_db, admin, gateway, claude)
    await _sign_up(desk, OWNER, "George")

    # Act
    await desk.front.on_text(_visitor(OWNER, "George"), "my events?")

    # Assert - who, which day, and the sums; no text anywhere in the row
    [row] = _costs(agent_db)
    assert (
        row.telegram_user_id,
        row.day,
        row.claude_calls,
        row.input_tokens,
        row.cache_read_tokens,
        row.output_tokens,
    ) == (OWNER, TODAY, 2, 200, 160, 40)


async def test_a_failed_answer_still_counts_and_keeps_what_it_cost(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """The calls made before the failure were paid for."""
    # Arrange
    claude = ScriptedClaude([calls("list_my_events"), fails(RuntimeError("boom"))])
    desk = _desk(agent_db, admin, gateway, claude)
    await _sign_up(desk, OWNER, "George")

    # Act
    reply = await desk.front.on_text(_visitor(OWNER, "George"), "my events?")

    # Assert
    [row] = _costs(agent_db)
    assert (reply.text == EN.our_bug, row.claude_calls, row.output_tokens) == (True, 1, 20)


async def test_forget_keeps_the_cost_without_whose_it_was(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange
    desk = _desk(agent_db, admin, gateway, ScriptedClaude([says("Hi!")]))
    _, code = await _party_with_invite(gateway, await new_user("Host"))
    await _sign_up(desk, DANA, "Dana", code)
    await desk.front.on_text(_visitor(DANA), "hi")
    asked = desk.front.on_forget(_visitor(DANA))

    # Act
    await desk.front.on_forget_confirmed(_visitor(DANA), asked.confirm_forget or 0)

    # Assert
    assert [(row.telegram_user_id, row.chat_id) for row in _costs(agent_db)] == [(0, 0)]


async def test_a_lost_cost_row_never_costs_the_answer(
    agent_db: Engine,
    admin: AdminClient,
    gateway: McpGateway,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange - recording fails (database gone after the count, say)
    desk = _desk(agent_db, admin, gateway, ScriptedClaude([says("Hi!")]))
    await _sign_up(desk, OWNER, "George")

    async def broken(row_id: int, calls: object) -> None:
        raise RuntimeError("database gone")

    monkeypatch.setattr(desk.front._usage, "record", broken)  # pyright: ignore[reportPrivateUsage]

    # Act
    with caplog.at_level(logging.ERROR):
        reply = await desk.front.on_text(_visitor(OWNER, "George"), "hi")

    # Assert
    assert (reply, "cost not recorded: error=RuntimeError" in caplog.text) == (Reply("Hi!"), True)


async def test_a_claude_outage_doesnt_use_up_the_day(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway, new_user: NewUser
) -> None:
    """The first Claude call failed: nothing was paid, so the place is given back."""
    # Arrange - a limit of 1
    claude = ScriptedClaude([fails(RuntimeError("overloaded")), says("Here now.")])
    desk = _desk(agent_db, admin, gateway, claude, daily_limit=1)
    _, code = await _party_with_invite(gateway, await new_user("Host"))
    await _sign_up(desk, DANA, "Dana", code)

    # Act
    first = await desk.front.on_text(_visitor(DANA), "hi")
    second = await desk.front.on_text(_visitor(DANA), "hi again")

    # Assert
    assert (first.text == EN.our_bug, second, len(_costs(agent_db))) == (
        True,
        Reply("Here now."),
        1,
    )


async def test_a_stuck_cost_write_doesnt_hold_the_reply_back(
    agent_db: Engine,
    admin: AdminClient,
    gateway: McpGateway,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reply is sent after the cost write: it gets its own short limit. Through the
    REAL run_in_session with the database really stuck: the worker thread blocks on a
    write lock (SQLite waits 5 s for it), which a time limit alone can't interrupt."""
    # Arrange - right before the REAL cost write, another connection takes the file's write
    # lock (the history is saved by then)
    blocker = agent_db.raw_connection()
    desk = _desk(agent_db, admin, gateway, ScriptedClaude([says("Hi!")]))
    await _sign_up(desk, OWNER, "George")
    usage = desk.front._usage  # pyright: ignore[reportPrivateUsage]
    real_record = usage.record

    async def record_while_locked(row_id: int, calls: Any) -> None:
        blocker.cursor().execute("BEGIN IMMEDIATE")
        await real_record(row_id, calls)

    monkeypatch.setattr(usage, "record", record_while_locked)
    monkeypatch.setattr(front_module, "BOOKKEEPING_SECONDS", 0.2)

    # Act
    try:
        started = time.monotonic()
        with caplog.at_level(logging.ERROR):
            reply = await desk.front.on_text(_visitor(OWNER, "George"), "hi")
        waited = time.monotonic() - started
    finally:
        blocker.rollback()  # the abandoned write then finishes (or gives up) on its own
        blocker.close()

    # Assert - back long before SQLite's 5 s wait is over
    assert (reply, waited < 2, "cost not recorded: error=TimeoutError" in caplog.text) == (
        Reply("Hi!"),
        True,
        True,
    )


# --- confirm buttons (actions.py) -------------------------------------------------------


async def _owner_with_event(desk: Desk, gateway: McpGateway) -> tuple[str, str]:
    """The owner signed up, with a real event: (their token, the event id)."""
    await _sign_up(desk, OWNER, "George")
    account = await desk.accounts.account_for(OWNER)
    assert account is not None
    async with gateway.connect(account.token) as mcp:
        event = json.loads((await mcp.call("create_event", NYE)).text)["event"]
    return account.token, event["id"]


def _expense_desk(engine: Engine, admin: AdminClient, gateway: McpGateway) -> Desk:
    """Claude proposes an expense (its event id from the owner's event, read at call time)."""
    return _desk(engine, admin, gateway, ScriptedClaude([]))


def _proposes(desk: Desk, event_id: str, amount: int = 120) -> None:
    desk.claude.steps = [  # after the steps already used (the script plays in order)
        *desk.claude.steps,
        calls("add_expense", event_id=event_id, amount=amount, description="Wine"),
        says(f"I'll add ₪{amount} for wine, paid by you. Tap Confirm."),
    ]


async def _expenses(gateway: McpGateway, token: str, event_id: str) -> list[dict[str, Any]]:
    async with gateway.connect(token) as mcp:
        return json.loads((await mcp.call("list_expenses", {"event_id": event_id})).text)[
            "expenses"
        ]


async def test_a_money_action_waits_for_confirm_and_runs_once(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange
    desk = _expense_desk(agent_db, admin, gateway)
    token, event_id = await _owner_with_event(desk, gateway)
    _proposes(desk, event_id)

    # Act - the proposal, then two taps on Confirm (a double tap)
    proposed = await desk.front.on_text(_visitor(OWNER, "George"), "I paid 120 for wine")
    before = await _expenses(gateway, token, event_id)
    assert proposed.confirm_action is not None
    done = await desk.front.on_action(
        _visitor(OWNER, "George"), proposed.confirm_action, confirm=True
    )
    again = await desk.front.on_action(
        _visitor(OWNER, "George"), proposed.confirm_action, confirm=True
    )

    # Assert - nothing before the tap; exactly one expense after; Claude will know
    with check:
        assert (proposed.text, before) == (
            "I'll add ₪120 for wine, paid by you. Tap Confirm."
            '\n\n➡️ Add an expense: amount 120 · "Wine"',
            [],
        )
    with check:
        # a second tap right after: nothing (George saw "expired" under "Done ✅")
        assert (done, again) == (Reply(EN.action_done), Reply(""))
    with check:
        assert len(await _expenses(gateway, token, event_id)) == 1
    history = await desk.history.messages(OWNER)
    with check:
        assert "(tapped Confirm. Results: add_expense -> " in json.dumps(history[-2]["content"])


async def test_cancel_runs_nothing_and_the_button_is_used_up(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange
    desk = _expense_desk(agent_db, admin, gateway)
    token, event_id = await _owner_with_event(desk, gateway)
    _proposes(desk, event_id)
    proposed = await desk.front.on_text(_visitor(OWNER, "George"), "I paid 120 for wine")
    assert proposed.confirm_action is not None

    # Act
    cancelled = await desk.front.on_action(
        _visitor(OWNER, "George"), proposed.confirm_action, confirm=False
    )
    late_yes = await desk.front.on_action(
        _visitor(OWNER, "George"), proposed.confirm_action, confirm=True
    )

    # Assert
    # Assert - the tap right after Cancel is silent (a double tap), and runs nothing
    assert (cancelled, late_yes, await _expenses(gateway, token, event_id)) == (
        Reply(EN.action_cancelled),
        Reply(""),
        [],
    )


async def test_only_the_newest_proposal_can_be_confirmed(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """The conversation moved on: an old button must not run an old idea."""
    # Arrange - 120 proposed, then 80
    desk = _expense_desk(agent_db, admin, gateway)
    token, event_id = await _owner_with_event(desk, gateway)
    _proposes(desk, event_id, 120)
    old = await desk.front.on_text(_visitor(OWNER, "George"), "I paid 120 for wine")
    _proposes(desk, event_id, 80)
    new = await desk.front.on_text(_visitor(OWNER, "George"), "no, 80")
    assert old.confirm_action is not None and new.confirm_action is not None

    # Act
    old_tap = await desk.front.on_action(
        _visitor(OWNER, "George"), old.confirm_action, confirm=True
    )
    new_tap = await desk.front.on_action(
        _visitor(OWNER, "George"), new.confirm_action, confirm=True
    )

    # Assert
    amounts = [e["amount"] for e in await _expenses(gateway, token, event_id)]
    assert (old_tap, new_tap, len(amounts)) == (Reply(EN.action_expired), Reply(EN.action_done), 1)


async def test_someone_elses_or_an_expired_button_does_nothing(
    agent_db: Engine,
    admin: AdminClient,
    gateway: McpGateway,
    new_user: NewUser,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange - the owner's proposal; Dana has an account too
    desk = _expense_desk(agent_db, admin, gateway)
    token, event_id = await _owner_with_event(desk, gateway)
    _, code = await _party_with_invite(gateway, await new_user("Host"))
    await _sign_up(desk, DANA, "Dana", code)
    _proposes(desk, event_id)
    proposed = await desk.front.on_text(_visitor(OWNER, "George"), "I paid 120 for wine")
    assert proposed.confirm_action is not None

    # Act - Dana taps the owner's id; then the owner taps after the time is up
    dana = await desk.front.on_action(_visitor(DANA), proposed.confirm_action, confirm=True)
    monkeypatch.setattr(actions_module, "ACTION_BUTTON_SECONDS", 0)
    late = await desk.front.on_action(
        _visitor(OWNER, "George"), proposed.confirm_action, confirm=True
    )

    # Assert
    assert (dana, late, await _expenses(gateway, token, event_id)) == (
        Reply(EN.action_expired),
        Reply(EN.action_expired),
        [],
    )


async def test_a_refused_confirmed_action_says_why(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange - an expense on an event that doesn't exist: the server refuses at the tap
    desk = _expense_desk(agent_db, admin, gateway)
    await _owner_with_event(desk, gateway)
    _proposes(desk, "evt_nope00")
    proposed = await desk.front.on_text(_visitor(OWNER, "George"), "I paid 120 for wine")
    assert proposed.confirm_action is not None

    # Act
    reply = await desk.front.on_action(
        _visitor(OWNER, "George"), proposed.confirm_action, confirm=True
    )

    # Assert - the server's own reason, after the fixed start
    assert reply.text.startswith(EN.action_failed.format(reason="")) and len(reply.text) > 30


async def test_a_confirmed_action_that_breaks_off_says_it_may_have_happened(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Never a bare "try again" after the call may have reached the server."""
    # Arrange
    desk = _expense_desk(agent_db, admin, gateway)
    _, event_id = await _owner_with_event(desk, gateway)
    _proposes(desk, event_id)
    proposed = await desk.front.on_text(_visitor(OWNER, "George"), "I paid 120 for wine")
    assert proposed.confirm_action is not None

    @asynccontextmanager
    async def breaks(token: str) -> AsyncIterator[Any]:
        raise httpx2.ReadTimeout("no answer")
        yield  # pragma: no cover

    monkeypatch.setattr(desk.front._gateway, "connect", breaks)  # pyright: ignore[reportPrivateUsage]

    # Act
    reply = await desk.front.on_action(
        _visitor(OWNER, "George"), proposed.confirm_action, confirm=True
    )

    # Assert
    assert reply == Reply(EN.action_maybe_line.format(line='Add an expense: amount 120 · "Wine"'))


async def test_forget_deletes_waiting_actions(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """Their arguments hold amounts and names."""
    # Arrange
    desk = _expense_desk(agent_db, admin, gateway)
    _, event_id = await _owner_with_event(desk, gateway)
    _proposes(desk, event_id)
    await desk.front.on_text(_visitor(OWNER, "George"), "I paid 120 for wine")
    asked = desk.front.on_forget(_visitor(OWNER, "George"))

    # Act
    await desk.front.on_forget_confirmed(_visitor(OWNER, "George"), asked.confirm_forget or 0)

    # Assert
    with Session(agent_db) as session:
        assert session.exec(select(PendingAction)).all() == []


async def test_a_proposal_that_cant_be_stored_says_ask_again(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Never a Confirm button that leads nowhere."""
    # Arrange
    desk = _expense_desk(agent_db, admin, gateway)
    _, event_id = await _owner_with_event(desk, gateway)
    _proposes(desk, event_id)

    async def broken(**kwargs: Any) -> int:
        raise RuntimeError("database gone")

    monkeypatch.setattr(desk.front._actions, "propose", broken)  # pyright: ignore[reportPrivateUsage]

    # Act
    reply = await desk.front.on_text(_visitor(OWNER, "George"), "I paid 120 for wine")

    # Assert - Claude's words, no button, and why
    assert reply == Reply(
        "I'll add ₪120 for wine, paid by you. Tap Confirm."
        f'\n\n➡️ Add an expense: amount 120 · "Wine"\n\n{EN.action_lost}'
    )


async def test_a_tap_without_an_account_or_with_a_broken_database(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    desk = _expense_desk(agent_db, admin, gateway)
    await _sign_up(desk, OWNER, "George")

    async def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("database gone")

    # Act - a stranger's tap; then the owner's tap while the database is broken
    stranger = await desk.front.on_action(_visitor(STRANGER), 1, confirm=True)
    monkeypatch.setattr(desk.front._actions, "take", broken)  # pyright: ignore[reportPrivateUsage]
    owner = await desk.front.on_action(_visitor(OWNER, "George"), 1, confirm=True)

    # Assert - nothing could have run in either case: no "may have happened"
    with check:
        assert stranger == Reply(EN.not_open.format(user_id=STRANGER))
    with check:
        assert owner == Reply(EN.our_bug)


def _states(engine: Engine) -> list[tuple[str, str | None, bool]]:
    with Session(engine) as session:
        rows = session.exec(select(PendingAction).order_by(PendingAction.id)).all()  # type: ignore[arg-type]
        return [(r.state, r.outcome, r.finished_at is not None) for r in rows]


@pytest.mark.parametrize(
    "last_step",
    [
        lambda request: message(text_block("I'll add ₪120 for"), stop="max_tokens"),
        lambda request: message(text_block("I can't help with that."), stop="refusal"),
        lambda request: message(),
    ],
    ids=["cut_off", "refused", "empty"],
)
async def test_no_button_under_a_cut_off_refused_or_empty_answer(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway, last_step: Any
) -> None:
    """No button without the words saying what it does."""
    # Arrange
    desk = _expense_desk(agent_db, admin, gateway)
    _, event_id = await _owner_with_event(desk, gateway)
    desk.claude.steps = [
        *desk.claude.steps,
        calls("add_expense", event_id=event_id, amount=120),
        last_step,
    ]

    # Act
    reply = await desk.front.on_text(_visitor(OWNER, "George"), "I paid 120 for wine")

    # Assert
    assert (reply.confirm_action, _states(agent_db)) == (None, [])


async def test_a_done_action_stays_done_when_writing_it_down_fails(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ "Something went wrong" after the expense was saved = they ask again = booked twice."""
    # Arrange
    desk = _expense_desk(agent_db, admin, gateway)
    token, event_id = await _owner_with_event(desk, gateway)
    _proposes(desk, event_id)
    proposed = await desk.front.on_text(_visitor(OWNER, "George"), "I paid 120 for wine")
    assert proposed.confirm_action is not None

    async def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("database gone")

    monkeypatch.setattr(desk.history, "add", broken)
    monkeypatch.setattr(desk.front._actions, "finish", broken)  # pyright: ignore[reportPrivateUsage]

    # Act
    reply = await desk.front.on_action(
        _visitor(OWNER, "George"), proposed.confirm_action, confirm=True
    )

    # Assert
    assert (reply, len(await _expenses(gateway, token, event_id))) == (Reply(EN.action_done), 1)


async def test_a_cancel_stays_cancelled_when_writing_it_down_fails(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    desk = _expense_desk(agent_db, admin, gateway)
    _, event_id = await _owner_with_event(desk, gateway)
    _proposes(desk, event_id)
    proposed = await desk.front.on_text(_visitor(OWNER, "George"), "I paid 120 for wine")
    assert proposed.confirm_action is not None

    async def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("database gone")

    monkeypatch.setattr(desk.history, "add", broken)

    # Act
    reply = await desk.front.on_action(
        _visitor(OWNER, "George"), proposed.confirm_action, confirm=False
    )

    # Assert
    assert reply == Reply(EN.action_cancelled)


async def test_how_each_tap_ended_is_kept(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """done / refused / unknown + finished: a confirmed row never finished = cut by a
    restart (B4 part 2(a) finds those)."""
    # Arrange - three proposals in turn: a good one, a refused one, one that breaks off
    desk = _expense_desk(agent_db, admin, gateway)
    _, event_id = await _owner_with_event(desk, gateway)
    george = _visitor(OWNER, "George")
    for target in (event_id, "evt_nope00"):
        _proposes(desk, target)
        tap = await desk.front.on_text(george, "an expense")
        assert tap.confirm_action is not None
        await desk.front.on_action(george, tap.confirm_action, confirm=True)
    _proposes(desk, event_id)
    tap = await desk.front.on_text(george, "an expense")
    assert tap.confirm_action is not None

    @asynccontextmanager
    async def breaks(token: str) -> AsyncIterator[Any]:
        raise httpx2.ReadTimeout("no answer")
        yield  # pragma: no cover

    monkeypatch.setattr(desk.front._gateway, "connect", breaks)  # pyright: ignore[reportPrivateUsage]

    # Act
    await desk.front.on_action(george, tap.confirm_action, confirm=True)

    # Assert - and Claude hears about the unknown one too
    with check:
        assert _states(agent_db) == [
            ("confirmed", "done", True),
            ("confirmed", "refused", True),
            ("confirmed", "unknown", True),
        ]
    history = await desk.history.messages(OWNER)
    with check:
        assert "it MAY have happened" in json.dumps(history[-2]["content"])


async def test_the_line_under_a_remove_button_names_the_guest(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """The most destructive tool: the person sees WHO before tapping, from the bot."""
    # Arrange - Dana joined the owner's event
    desk = _expense_desk(agent_db, admin, gateway)
    token, event_id = await _owner_with_event(desk, gateway)
    async with gateway.connect(token) as mcp:
        code = json.loads((await mcp.call("create_invite", {"event_id": event_id})).text)["code"]
    await _sign_up(desk, DANA, "Dana", code)
    dana_id = (await _guests(gateway, token, event_id))["Dana"]
    desk.claude.steps = [
        *desk.claude.steps,
        calls("remove_guest", event_id=event_id, user_id=dana_id),
        says("Remove Dana from the party? Tap Confirm."),
    ]

    # Act
    reply = await desk.front.on_text(_visitor(OWNER, "George"), "remove Dana")

    # Assert
    assert reply.text.endswith("\n\n➡️ Remove a guest: Dana") and reply.confirm_action is not None


async def test_several_expenses_under_one_button_run_in_order(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """The soft-launch bug: "steaks for 20 and cheese for 800" recorded only the first."""
    # Arrange - two expenses, plus one on an event that doesn't exist (refused at the tap)
    desk = _expense_desk(agent_db, admin, gateway)
    token, event_id = await _owner_with_event(desk, gateway)
    desk.claude.steps = [
        *desk.claude.steps,
        lambda request: message(
            tool_use("add_expense", event_id=event_id, amount=20, description="Steaks"),
            tool_use("add_expense", event_id=event_id, amount=800, description="Cheese"),
            tool_use("add_expense", event_id="evt_nope00", amount=5, description="Bread"),
        ),
        says("Add all three? Tap Confirm."),
    ]
    proposed = await desk.front.on_text(_visitor(OWNER, "George"), "steaks 20, cheese 800, bread 5")
    assert proposed.confirm_action is not None

    # Act
    reply = await desk.front.on_action(
        _visitor(OWNER, "George"), proposed.confirm_action, confirm=True
    )

    # Assert - one line each under the button; ✅ / ❌ each after; both real ones saved
    with check:
        assert proposed.text.endswith(  # one heading (George, 2026-12-22)
            "➡️ Add an expense (×3):\n"
            '• amount 20 · "Steaks"\n'
            '• amount 800 · "Cheese"\n'
            '• amount 5 · "Bread"'
        )
    lines = reply.text.split("\n")
    with check:
        assert lines[:3] == [  # mixed outcomes: each line keeps its own mark
            "Add an expense (×3):",
            '✅ amount 20 · "Steaks"',
            '✅ amount 800 · "Cheese"',
        ]
    with check:
        assert lines[3].startswith('❌ amount 5 · "Bread": ')
    with check:
        assert "evt_nope00" not in reply.text  # ids mean nothing to a person
    with check:
        assert sorted(e["amount"] for e in await _expenses(gateway, token, event_id)) == [
            "₪20.00",
            "₪800.00",
        ]
    with check:
        assert _states(agent_db) == [("confirmed", "partial", True)]


async def test_a_batch_that_breaks_off_says_what_did_and_didnt_happen(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange - three expenses; the second call breaks off
    desk = _expense_desk(agent_db, admin, gateway)
    _, event_id = await _owner_with_event(desk, gateway)
    desk.claude.steps = [
        *desk.claude.steps,
        lambda request: message(
            *(
                tool_use("add_expense", event_id=event_id, amount=n, description="Snacks")
                for n in (1, 2, 3)
            )
        ),
        says("Add all three? Tap Confirm."),
    ]
    proposed = await desk.front.on_text(_visitor(OWNER, "George"), "three expenses")
    assert proposed.confirm_action is not None
    real_connect = desk.front._gateway.connect  # pyright: ignore[reportPrivateUsage]

    @asynccontextmanager
    async def second_breaks(token: str) -> AsyncIterator[Any]:
        async with real_connect(token) as mcp:
            real_call, calls_made = mcp.call, []

            async def call(name: str, arguments: dict[str, object]) -> Any:
                calls_made.append(name)
                if len(calls_made) == 2:
                    raise httpx2.ReadTimeout("no answer")
                return await real_call(name, arguments)

            mcp.call = call  # type: ignore[method-assign]
            yield mcp

    monkeypatch.setattr(desk.front._gateway, "connect", second_breaks)  # pyright: ignore[reportPrivateUsage]

    # Act
    reply = await desk.front.on_action(
        _visitor(OWNER, "George"), proposed.confirm_action, confirm=True
    )

    # Assert - the first done, the second MAY have happened, the third wasn't run
    assert reply.text.split("\n") == [
        '✅ Add an expense: amount 1 · "Snacks"',
        EN.action_maybe_line.format(line='Add an expense: amount 2 · "Snacks"'),
        EN.action_not_run_line.format(line='Add an expense: amount 3 · "Snacks"'),
    ]


async def test_a_bad_close_after_every_call_answered_is_a_normal_finish(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every result is known: no "may have happened" next to a ✅ (review #1). The calls
    go through the REAL client; only closing the connection fails."""
    # Arrange
    desk = _expense_desk(agent_db, admin, gateway)
    token, event_id = await _owner_with_event(desk, gateway)
    _proposes(desk, event_id)
    proposed = await desk.front.on_text(_visitor(OWNER, "George"), "I paid 120 for wine")
    assert proposed.confirm_action is not None
    real_connect = desk.front._gateway.connect  # pyright: ignore[reportPrivateUsage]

    @asynccontextmanager
    async def closes_badly(token_: str) -> AsyncIterator[Any]:
        async with real_connect(token_) as mcp:
            yield mcp
        raise httpx2.ReadTimeout("closing failed")

    monkeypatch.setattr(desk.front._gateway, "connect", closes_badly)  # pyright: ignore[reportPrivateUsage]

    # Act
    reply = await desk.front.on_action(
        _visitor(OWNER, "George"), proposed.confirm_action, confirm=True
    )

    # Assert
    monkeypatch.undo()  # the check below connects too
    with check:
        assert reply == Reply(EN.action_done)
    with check:
        assert (_states(agent_db), len(await _expenses(gateway, token, event_id))) == (
            [("confirmed", "done", True)],
            1,
        )


async def test_claude_hears_what_waits_and_the_person_hears_a_button_was_replaced(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """ "Also wine 50" before tapping must not silently drop the waiting one (review #2);
    and the bot's lines are in the history, so Claude knows what it proposed (#3)."""
    # Arrange - 20 proposed, not tapped
    desk = _expense_desk(agent_db, admin, gateway)
    _, event_id = await _owner_with_event(desk, gateway)
    _proposes(desk, event_id, 20)
    await desk.front.on_text(_visitor(OWNER, "George"), "wine 20")

    # Act - more, before the tap
    _proposes(desk, event_id, 50)
    second = await desk.front.on_text(_visitor(OWNER, "George"), "also wine 50")

    # Assert
    note = _note_of(desk.claude.requests, "also wine 50")
    with check:
        assert 'waiting for Confirm: "Add an expense: amount 20 · \\"Wine\\""' in note
    with check:
        assert second.text.endswith(EN.action_replaced)
    history = await desk.history.messages(OWNER)
    with check:
        assert '➡️ Add an expense: amount 20 · \\"Wine\\"' in json.dumps(
            history[-3]["content"], ensure_ascii=False
        )


async def test_the_reply_after_a_tap_is_in_the_proposals_language(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """A tap has no text: the Telegram app language (English here) mustn't mix with the
    Russian lines (review #4)."""
    # Arrange - proposed in Russian
    desk = _expense_desk(agent_db, admin, gateway)
    _, event_id = await _owner_with_event(desk, gateway)
    _proposes(desk, event_id)
    proposed = await desk.front.on_text(_visitor(OWNER, "George", lang="ru"), "вино 120")
    assert proposed.confirm_action is not None

    # Act - the tap, from an English Telegram app
    reply = await desk.front.on_action(
        _visitor(OWNER, "George", lang="en"), proposed.confirm_action, confirm=True
    )

    # Assert
    assert reply == Reply(RU.action_done)


def _note_of(requests: list[dict[str, Any]], text: str) -> str:
    """The <context> note of the message `text`, as Claude got it (its first request)."""
    for request in requests:
        turn = request["messages"][-1]["content"]
        if isinstance(turn, list) and turn[-1].get("text") == text:
            return turn[0]["text"]
    raise AssertionError(f"no request answered {text!r}")


async def test_an_expired_button_isnt_reported_as_replaced(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange - a proposal whose 15 minutes are over
    desk = _expense_desk(agent_db, admin, gateway)
    _, event_id = await _owner_with_event(desk, gateway)
    _proposes(desk, event_id, 20)
    await desk.front.on_text(_visitor(OWNER, "George"), "wine 20")
    monkeypatch.setattr(actions_module, "ACTION_BUTTON_SECONDS", 0)

    # Act
    _proposes(desk, event_id, 50)
    second = await desk.front.on_text(_visitor(OWNER, "George"), "wine 50")

    # Assert - no "earlier button" line, and nothing listed as waiting
    with check:
        assert not second.text.endswith(EN.action_replaced)
    with check:
        assert "waiting for Confirm" not in _note_of(desk.claude.requests, "wine 50")


async def test_a_broken_waiting_read_still_answers(
    agent_db: Engine,
    admin: AdminClient,
    gateway: McpGateway,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Best effort: without it Claude only doesn't know what waits."""
    # Arrange
    desk = _desk(agent_db, admin, gateway, ScriptedClaude([says("Hi!")]))
    await _sign_up(desk, OWNER, "George")

    async def broken(**kwargs: Any) -> list[str]:
        raise RuntimeError("database gone")

    monkeypatch.setattr(desk.front._actions, "waiting_lines", broken)  # pyright: ignore[reportPrivateUsage]

    # Act
    with caplog.at_level(logging.ERROR):
        reply = await desk.front.on_text(_visitor(OWNER, "George"), "hi")

    # Assert
    assert (reply, "waiting not read: error=RuntimeError" in caplog.text) == (Reply("Hi!"), True)


async def test_waiting_actions_are_per_person_within_a_chat(agent_db: Engine) -> None:
    """For B3's groups: A's waiting payment never reaches B's note, and B's proposal
    doesn't replace A's button (both in chat 99)."""
    # Arrange
    from eventer_agent.agent.loop import Proposal, ProposedCall

    actions = DbActions(agent_db)
    payment = Proposal((ProposedCall("record_payment", {"amount": 5}),))
    a_id, _ = await actions.propose(
        user_id=OWNER, chat_id=99, lang="en", proposal=payment, lines=["A pays 5"]
    )

    # Act
    _, replaced = await actions.propose(
        user_id=DANA, chat_id=99, lang="en", proposal=payment, lines=["B pays 5"]
    )

    # Assert
    with check:
        assert replaced is False
    with check:
        assert await actions.waiting_lines(chat_id=99, user_id=DANA) == ["B pays 5"]
    with check:
        assert await actions.take(a_id, user_id=OWNER, decision="cancelled") is not None


# --- notices to the people involved (notices.py) ----------------------------------------


async def _owner_and_dana(desk: Desk, gateway: McpGateway) -> tuple[str, str, str]:
    """(owner token, event id, Dana's eventer id): Dana joined by link and wrote in Hebrew."""
    token, event_id = await _owner_with_event(desk, gateway)
    async with gateway.connect(token) as mcp:
        code = json.loads((await mcp.call("create_invite", {"event_id": event_id})).text)["code"]
    await _sign_up(desk, DANA, "Dana", code)
    desk.claude.steps = [*desk.claude.steps, says("שלום!")]
    await desk.front.on_text(_visitor(DANA, lang="he"), "שלום")
    return token, event_id, (await _guests(gateway, token, event_id))["Dana"]


async def _tap(desk: Desk, step: Any) -> Reply:
    """The owner asks, Claude proposes `step`'s calls, the owner confirms."""
    desk.claude.steps = [*desk.claude.steps, step, says("Tap Confirm.")]
    proposed = await desk.front.on_text(_visitor(OWNER, "George"), "do it")
    assert proposed.confirm_action is not None
    return await desk.front.on_action(
        _visitor(OWNER, "George"), proposed.confirm_action, confirm=True
    )


async def test_an_expense_split_tells_the_others_their_share_in_their_language(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange - split among the owner, Dana and someone with no account here
    desk = _expense_desk(agent_db, admin, gateway)
    token, event_id, dana_id = await _owner_and_dana(desk, gateway)
    async with gateway.connect(token) as mcp:
        code = json.loads((await mcp.call("create_invite", {"event_id": event_id})).text)["code"]
    stranger = await new_user("Maya")
    async with gateway.connect(stranger) as mcp:
        await mcp.call("join_event", {"invite_code": code})
    maya_id = (await _guests(gateway, token, event_id))["Maya"]
    owner_id = (await _guests(gateway, token, event_id))["George"]

    # Act
    reply = await _tap(
        desk,
        calls(
            "add_expense",
            event_id=event_id,
            amount=90,
            description="Wine",
            split_among=[owner_id, dana_id, maya_id],
        ),
    )

    # Assert - only Dana (the tapper is told by the reply; Maya has no account here)
    with check:
        assert reply.notices == (
            Notice(
                DANA,
                HE.notice_share.format(who="George", what="Wine", amount="₪90.00", share="₪30.00"),
            ),
        )
    history = await desk.history.messages(DANA)
    with check:
        assert HE.notice_share.split("{")[0] in json.dumps(history[-1], ensure_ascii=False)


async def test_a_payment_tells_the_other_person(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange
    desk = _expense_desk(agent_db, admin, gateway)
    _, event_id, dana_id = await _owner_and_dana(desk, gateway)

    # Act - the owner paid Dana back
    reply = await _tap(desk, calls("record_payment", event_id=event_id, amount=50, to_user=dana_id))

    # Assert
    assert reply.notices == (
        Notice(DANA, HE.notice_paid_you.format(who="George", amount="₪50.00")),
    )


async def test_the_santa_draw_tells_every_other_guest_and_no_target(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange - Santa set up for the owner and Dana
    desk = _expense_desk(agent_db, admin, gateway)
    token, event_id, _ = await _owner_and_dana(desk, gateway)
    async with gateway.connect(token) as mcp:
        assert not (await mcp.call("santa_setup", {"event_id": event_id})).is_error

    # Act
    reply = await _tap(desk, calls("santa_draw", event_id=event_id))

    # Assert
    assert reply.notices == (Notice(DANA, HE.notice_santa),)


async def test_a_refused_action_tells_nobody(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange
    desk = _expense_desk(agent_db, admin, gateway)
    await _owner_and_dana(desk, gateway)

    # Act - an expense on an event that doesn't exist
    reply = await _tap(desk, calls("add_expense", event_id="evt_nope00", amount=5, description="x"))

    # Assert
    assert reply.notices == ()


async def test_several_expenses_in_one_tap_reach_each_person_as_one_message(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """Review bug: Dana heard only about the steaks, not the cheese."""
    # Arrange
    desk = _expense_desk(agent_db, admin, gateway)
    token, event_id, dana_id = await _owner_and_dana(desk, gateway)
    owner_id = (await _guests(gateway, token, event_id))["George"]
    split = [owner_id, dana_id]

    # Act
    reply = await _tap(
        desk,
        lambda request: message(
            tool_use(
                "add_expense", event_id=event_id, amount=20, description="Steaks", split_among=split
            ),
            tool_use(
                "add_expense",
                event_id=event_id,
                amount=800,
                description="Cheese",
                split_among=split,
            ),
        ),
    )

    # Assert - one message, both lines
    assert reply.notices == (
        Notice(
            DANA,
            HE.notice_share.format(who="George", what="Steaks", amount="₪20.00", share="₪10.00")
            + "\n"
            + HE.notice_share.format(
                who="George", what="Cheese", amount="₪800.00", share="₪400.00"
            ),
        ),
    )


async def test_the_host_changing_dana_s_expense_tells_her_who_changed_it(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """Dana paid, only George shares it: she has no share but must hear the change."""
    # Arrange - Dana's own expense, for George alone
    desk = _expense_desk(agent_db, admin, gateway)
    token, event_id, _ = await _owner_and_dana(desk, gateway)
    owner_id = (await _guests(gateway, token, event_id))["George"]
    dana = await desk.accounts.account_for(DANA)
    assert dana is not None
    async with gateway.connect(dana.token) as mcp:
        added = await mcp.call(
            "add_expense",
            {"event_id": event_id, "amount": 90, "description": "Wine", "split_among": [owner_id]},
        )
    expense_id = json.loads(added.text)["expense"]["id"]

    # Act - the host changes it
    reply = await _tap(desk, calls("update_expense", expense_id=expense_id, amount=100))

    # Assert
    assert reply.notices == (
        Notice(DANA, HE.notice_expense_changed.format(who="George", what="Wine", amount="₪100.00")),
    )


async def test_a_failing_santa_lookup_keeps_the_other_notices(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange - one tap: the draw and a payment to Dana; the guest lookup's connection fails
    desk = _expense_desk(agent_db, admin, gateway)
    token, event_id, dana_id = await _owner_and_dana(desk, gateway)
    async with gateway.connect(token) as mcp:
        await mcp.call("santa_setup", {"event_id": event_id})
    real_connect, opened = desk.front._gateway.connect, []  # pyright: ignore[reportPrivateUsage]

    @asynccontextmanager
    async def second_fails(token_: str) -> AsyncIterator[Any]:
        opened.append(token_)
        if len(opened) == 2:  # the lookup's own connection
            raise httpx2.ConnectError("down")
        async with real_connect(token_) as mcp:
            yield mcp

    # Act
    desk.claude.steps = [
        *desk.claude.steps,
        lambda request: message(
            tool_use("santa_draw", event_id=event_id),
            tool_use("record_payment", event_id=event_id, amount=50, to_user=dana_id),
        ),
        says("Tap Confirm."),
    ]
    proposed = await desk.front.on_text(_visitor(OWNER, "George"), "draw and pay Dana")
    assert proposed.confirm_action is not None
    monkeypatch.setattr(desk.front._gateway, "connect", second_fails)  # pyright: ignore[reportPrivateUsage]
    reply = await desk.front.on_action(
        _visitor(OWNER, "George"), proposed.confirm_action, confirm=True
    )

    # Assert - the payment notice still goes; only the Santa one is lost
    assert reply.notices == (
        Notice(DANA, HE.notice_paid_you.format(who="George", amount="₪50.00")),
    )


async def test_the_language_is_written_only_when_it_changes(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    desk = _desk(agent_db, admin, gateway, ScriptedClaude([says("1"), says("2"), says("3")]))
    await _sign_up(desk, OWNER, "George")
    real_set, written = desk.accounts.set_lang, []

    async def counting(user_id: int, lang: Any) -> None:
        written.append(lang)
        await real_set(user_id, lang)

    monkeypatch.setattr(desk.accounts, "set_lang", counting)

    # Act - English, English, Russian
    for lang in ("en", "en", "ru"):
        await desk.front.on_text(_visitor(OWNER, "George", lang=lang), "hi")

    # Assert - the first message saves it, the same again doesn't, a change does
    assert written == ["en", "ru"]


async def test_a_batch_break_off_still_tells_about_the_calls_that_ran(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange - two payments to Dana; the second call breaks off
    desk = _expense_desk(agent_db, admin, gateway)
    _, event_id, dana_id = await _owner_and_dana(desk, gateway)
    desk.claude.steps = [
        *desk.claude.steps,
        lambda request: message(
            tool_use("record_payment", event_id=event_id, amount=10, to_user=dana_id),
            tool_use("record_payment", event_id=event_id, amount=20, to_user=dana_id),
        ),
        says("Tap Confirm."),
    ]
    proposed = await desk.front.on_text(_visitor(OWNER, "George"), "paid Dana 10 and 20")
    assert proposed.confirm_action is not None
    real_connect = desk.front._gateway.connect  # pyright: ignore[reportPrivateUsage]

    @asynccontextmanager
    async def second_breaks(token: str) -> AsyncIterator[Any]:
        async with real_connect(token) as mcp:
            real_call, made = mcp.call, []

            async def call(name: str, arguments: dict[str, object]) -> Any:
                made.append(name)
                if len(made) == 2:
                    raise httpx2.ReadTimeout("no answer")
                return await real_call(name, arguments)

            mcp.call = call  # type: ignore[method-assign]
            yield mcp

    monkeypatch.setattr(desk.front._gateway, "connect", second_breaks)  # pyright: ignore[reportPrivateUsage]

    # Act
    reply = await desk.front.on_action(
        _visitor(OWNER, "George"), proposed.confirm_action, confirm=True
    )

    # Assert - Dana hears about the ₪10 that happened, not the ₪20 that may not have
    assert reply.notices == (
        Notice(DANA, HE.notice_paid_you.format(who="George", amount="₪10.00")),
    )


async def test_a_notice_failure_never_turns_done_into_a_failure(
    agent_db: Engine,
    admin: AdminClient,
    gateway: McpGateway,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The payment ran: "something went wrong" now = they ask again = paid twice."""
    # Arrange - working out who to tell blows up
    desk = _expense_desk(agent_db, admin, gateway)
    _, event_id, dana_id = await _owner_and_dana(desk, gateway)

    def broken(*args: Any, **kwargs: Any) -> list[Any]:
        raise TypeError("odd result")

    monkeypatch.setattr(front_module, "who_to_tell", broken)

    # Act
    with caplog.at_level(logging.ERROR):
        reply = await _tap(
            desk, calls("record_payment", event_id=event_id, amount=50, to_user=dana_id)
        )

    # Assert
    assert (reply, "notices not worked out: error=TypeError" in caplog.text) == (
        Reply(EN.action_done),
        True,
    )


async def test_two_equal_expenses_are_two_lines(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """Two runs to the shop for beer at ₪20: two shares, not one."""
    # Arrange
    desk = _expense_desk(agent_db, admin, gateway)
    token, event_id, dana_id = await _owner_and_dana(desk, gateway)
    split = [(await _guests(gateway, token, event_id))["George"], dana_id]
    beer = {"event_id": event_id, "amount": 20, "description": "Beer", "split_among": split}

    # Act
    reply = await _tap(
        desk,
        lambda request: message(tool_use("add_expense", **beer), tool_use("add_expense", **beer)),
    )

    # Assert
    line = HE.notice_share.format(who="George", what="Beer", amount="₪20.00", share="₪10.00")
    assert reply.notices == (Notice(DANA, f"{line}\n{line}"),)


async def test_after_forget_and_joining_again_notices_are_in_her_language_again(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange - Dana writes in Russian, forgets, and joins again (Russian Telegram)
    desk = _expense_desk(agent_db, admin, gateway)
    token, event_id = await _owner_with_event(desk, gateway)
    async with gateway.connect(token) as mcp:
        code = json.loads((await mcp.call("create_invite", {"event_id": event_id})).text)["code"]
    await _sign_up(desk, DANA, "Dana", code)
    desk.claude.steps = [*desk.claude.steps, says("Привет!")]
    await desk.front.on_text(_visitor(DANA, lang="ru"), "привет")
    asked = desk.front.on_forget(_visitor(DANA, lang="ru"))
    await desk.front.on_forget_confirmed(_visitor(DANA, lang="ru"), asked.confirm_forget or 0)
    await desk.front.on_start(_visitor(DANA, lang="ru"), code)
    await desk.front.on_text(_visitor(DANA, lang="ru"), "Dana")
    dana_id = (await _guests(gateway, token, event_id))["Dana"]

    # Act - the owner pays her
    reply = await _tap(desk, calls("record_payment", event_id=event_id, amount=50, to_user=dana_id))

    # Assert
    assert reply.notices == (
        Notice(DANA, RU.notice_paid_you.format(who="George", amount="₪50.00")),
    )


async def test_a_failing_history_write_still_sends_the_notices(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    desk = _expense_desk(agent_db, admin, gateway)
    _, event_id, dana_id = await _owner_and_dana(desk, gateway)

    async def broken(turns: Any) -> None:
        raise RuntimeError("database gone")

    monkeypatch.setattr(desk.history, "add_many", broken)

    # Act
    reply = await _tap(desk, calls("record_payment", event_id=event_id, amount=50, to_user=dana_id))

    # Assert
    assert reply.notices == (
        Notice(DANA, HE.notice_paid_you.format(who="George", amount="₪50.00")),
    )


BUDGET, SLOW = 3.0, 1.8


async def test_a_slow_santa_lookup_costs_only_its_own_budget(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each stage has its own budget: the lookup takes most of one, the contacts read most
    of another - neither is over ITS limit, so nothing is lost (one shared budget lost
    the payment line too)."""
    # Arrange - a draw and a payment to Dana in one tap
    desk = _expense_desk(agent_db, admin, gateway)
    token, event_id, dana_id = await _owner_and_dana(desk, gateway)
    async with gateway.connect(token) as mcp:
        await mcp.call("santa_setup", {"event_id": event_id})
    desk.claude.steps = [
        *desk.claude.steps,
        lambda request: message(
            tool_use("santa_draw", event_id=event_id),
            tool_use("record_payment", event_id=event_id, amount=50, to_user=dana_id),
        ),
        says("Tap Confirm."),
    ]
    proposed = await desk.front.on_text(_visitor(OWNER, "George"), "draw and pay Dana")
    assert proposed.confirm_action is not None
    # Each wait is 60% of ITS stage's budget: the real work keeps 1.2 s (a slow CI runner
    # needed more than 0.3 s), and the two waits together (3.6 s) are over ONE budget - so a
    # shared budget would still lose a line.
    monkeypatch.setattr(front_module, "BOOKKEEPING_SECONDS", BUDGET)
    real_connect = desk.front._gateway.connect  # pyright: ignore[reportPrivateUsage]
    real_contacts = desk.accounts.contacts
    opened: list[str] = []

    @asynccontextmanager
    async def slow_second(token_: str) -> AsyncIterator[Any]:
        opened.append(token_)
        if len(opened) == 2:  # the lookup's own connection
            await anyio.sleep(SLOW)
        async with real_connect(token_) as mcp:
            yield mcp

    async def slow_contacts(ids: Any) -> Any:
        await anyio.sleep(SLOW)
        return await real_contacts(ids)

    monkeypatch.setattr(desk.front._gateway, "connect", slow_second)  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(desk.accounts, "contacts", slow_contacts)

    # Act
    reply = await desk.front.on_action(
        _visitor(OWNER, "George"), proposed.confirm_action, confirm=True
    )

    # Assert - both lines, one message
    paid = HE.notice_paid_you.format(who="George", amount="₪50.00")
    assert reply.notices == (Notice(DANA, f"{paid}\n{HE.notice_santa}"),)


async def test_a_slow_history_write_still_sends_the_notices(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Through the REAL run_in_session with the database really stuck (CLAUDE.md): another
    connection holds the write lock right before the history write. The stage's limit
    must really stop waiting - SQLite alone would wait 5 s - and the messages still go."""
    # Arrange
    desk = _expense_desk(agent_db, admin, gateway)
    _, event_id, dana_id = await _owner_and_dana(desk, gateway)
    monkeypatch.setattr(front_module, "BOOKKEEPING_SECONDS", 0.3)
    blocker = agent_db.raw_connection()
    real_add_many = desk.history.add_many

    async def add_while_locked(turns: Any) -> None:
        blocker.cursor().execute("BEGIN IMMEDIATE")
        await real_add_many(turns)

    monkeypatch.setattr(desk.history, "add_many", add_while_locked)

    # Act
    try:
        started = time.monotonic()
        reply = await _tap(
            desk, calls("record_payment", event_id=event_id, amount=50, to_user=dana_id)
        )
        waited = time.monotonic() - started
    finally:
        blocker.rollback()
        blocker.close()

    # Assert
    assert (reply.notices, waited < 3) == (
        (Notice(DANA, HE.notice_paid_you.format(who="George", amount="₪50.00")),),
        True,
    )


# --- the host hears who joined (George, 2026-12-20: "only the host") ---------------------


async def _owner_party_with_invite(desk: Desk, gateway: McpGateway) -> tuple[str, str, str]:
    """The owner (George, with an account here) and his party: (token, event id, code)."""
    token, event_id = await _owner_with_event(desk, gateway)
    async with gateway.connect(token) as mcp:
        invite = json.loads((await mcp.call("create_invite", {"event_id": event_id})).text)
    return token, event_id, invite["code"]


async def test_the_host_is_told_when_someone_new_joins(desk: Desk, gateway: McpGateway) -> None:
    # Arrange
    _, _, code = await _owner_party_with_invite(desk, gateway)

    # Act - Dana signs up by the link
    joined = await _sign_up(desk, DANA, "Dana", code)

    # Assert - the welcome explains the bot; only the host gets "Dana joined", also noted
    # in his history so Claude can explain it
    told = EN.notice_joined.format(who="Dana", title="New Year party")
    with check:
        assert (joined.text, joined.menu) == (
            EN.joined.format(name="Dana", title="New Year party"),
            True,
        )
    with check:
        assert joined.notices == (Notice(OWNER, told),)
    with check:
        assert (await desk.history.messages(OWNER))[-1] == {"role": "assistant", "content": told}


async def test_the_host_is_told_in_his_own_language(desk: Desk, gateway: McpGateway) -> None:
    # Arrange
    _, _, code = await _owner_party_with_invite(desk, gateway)
    await desk.accounts.set_lang(OWNER, "ru")

    # Act
    joined = await _sign_up(desk, DANA, "Dana", code)

    # Assert
    told = RU.notice_joined.format(who="Dana", title="New Year party")
    assert joined.notices == (Notice(OWNER, told),)


async def test_opening_the_link_again_tells_nobody_but_a_second_party_does(
    desk: Desk, gateway: McpGateway
) -> None:
    # Arrange - Dana is in George's first party; he makes a second one
    token, _, first = await _owner_party_with_invite(desk, gateway)
    await _sign_up(desk, DANA, "Dana", first)
    _, second = await _party_with_invite(gateway, token)

    # Act
    again = await desk.front.on_start(_visitor(DANA), first)
    other = await desk.front.on_start(_visitor(DANA), second)

    # Assert
    with check:
        assert (again.text, again.notices) == (
            EN.already_joined.format(title="New Year party"),
            (),
        )
    with check:
        assert other.notices == (
            Notice(OWNER, EN.notice_joined.format(who="Dana", title="New Year party")),
        )


async def test_the_owner_joining_his_own_party_tells_nobody(
    desk: Desk, gateway: McpGateway
) -> None:
    # Arrange
    _, _, code = await _owner_party_with_invite(desk, gateway)

    # Act
    reply = await desk.front.on_start(_visitor(OWNER, "George"), code)

    # Assert
    assert reply.notices == ()


class GuestListFails(McpGateway):
    """The join works; the connection after it (the guest list for the host) is refused."""

    def __init__(self, real: McpGateway) -> None:
        self._real = real
        self.connections = 0

    @asynccontextmanager
    async def connect(self, token: str) -> AsyncIterator[McpSession]:
        self.connections += 1
        if self.connections > 1:
            raise httpx2.ConnectError("refused")
        async with self._real.connect(token) as session:
            yield session


async def test_a_failed_host_lookup_never_spoils_the_welcome(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange - George's party, then a desk whose second connection fails
    owner_desk = _desk(agent_db, admin, gateway)
    _, _, code = await _owner_party_with_invite(owner_desk, gateway)
    flaky = GuestListFails(gateway)
    desk = _desk(agent_db, admin, gateway, join_gateway=flaky)

    # Act
    joined = await _sign_up(desk, DANA, "Dana", code)

    # Assert - welcomed and in the event; the host just isn't told
    with check:
        assert (joined.text, joined.notices) == (
            EN.joined.format(name="Dana", title="New Year party"),
            (),
        )
    with check:  # the join, the guest list, the host check for the menu (refused: no 🎉)
        assert (flaky.connections, joined.host) == (3, False)


class LostAnswerOnce(McpGateway):
    """The first join_event HAPPENS on the server, but its answer never arrives."""

    def __init__(self, real: McpGateway) -> None:
        self._real = real
        self.lost = False

    @asynccontextmanager
    async def connect(self, token: str) -> AsyncIterator[Any]:
        async with self._real.connect(token) as session:
            yield _LosesFirstJoin(session, self)


class _LosesFirstJoin:
    def __init__(self, session: McpSession, owner: LostAnswerOnce) -> None:
        self._session, self._owner = session, owner

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        outcome = await self._session.call(name, arguments)
        if name == "join_event" and not self._owner.lost:
            self._owner.lost = True
            raise httpx2.ReadTimeout("the answer was lost")
        return outcome


async def test_a_join_finished_after_a_lost_answer_doesnt_tell_the_host(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """The retry finds her "already" in: the host was never told - accepted (rare), and
    "already" can't tell a lost answer from someone opening the link twice."""
    # Arrange
    owner_desk = _desk(agent_db, admin, gateway)
    _, _, code = await _owner_party_with_invite(owner_desk, gateway)
    desk = _desk(agent_db, admin, gateway, join_gateway=LostAnswerOnce(gateway))

    # Act
    lost = await _sign_up(desk, DANA, "Dana", code)
    retried = await desk.front.on_text(_visitor(DANA), "hello?")

    # Assert - the welcome on the retry, without a message to the host
    with check:
        assert lost.text != EN.joined.format(name="Dana", title="New Year party")
    with check:
        assert (retried.text, retried.notices) == (
            EN.joined.format(name="Dana", title="New Year party"),
            (),
        )


async def test_the_host_hears_when_the_newcomer_confirms_a_typed_name(
    desk: Desk, gateway: McpGateway
) -> None:
    """The commonest path: a typed name, then the "Yes" tap creates, joins and tells."""
    # Arrange
    _, _, code = await _owner_party_with_invite(desk, gateway)
    await desk.front.on_start(_visitor(DANA), code)
    confirm = await desk.front.on_text(_visitor(DANA), "Dana K")
    assert confirm.confirm_name is not None

    # Act
    joined = await desk.front.on_name_confirmed(_visitor(DANA), confirm.confirm_name)

    # Assert
    assert (joined.text, joined.notices) == (
        EN.joined.format(name="Dana K", title="New Year party"),
        (Notice(OWNER, EN.notice_joined.format(who="Dana K", title="New Year party")),),
    )


class GuestListHangs(McpGateway):
    """The join works; the connection after it (the host lookup) never answers."""

    def __init__(self, real: McpGateway) -> None:
        self._real = real
        self.connections = 0

    @asynccontextmanager
    async def connect(self, token: str) -> AsyncIterator[McpSession]:
        self.connections += 1
        if self.connections > 1:
            await anyio.sleep_forever()
        async with self._real.connect(token) as session:
            yield session


async def test_a_slow_host_lookup_costs_only_the_hosts_message(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange
    monkeypatch.setattr(front_module, "BOOKKEEPING_SECONDS", 0.3)
    owner_desk = _desk(agent_db, admin, gateway)
    _, _, code = await _owner_party_with_invite(owner_desk, gateway)
    desk = _desk(agent_db, admin, gateway, join_gateway=GuestListHangs(gateway))

    # Act - well within the sign-up's own limit
    with anyio.fail_after(5):
        joined = await _sign_up(desk, DANA, "Dana", code)

    # Assert
    assert (joined.text, joined.menu, joined.notices) == (
        EN.joined.format(name="Dana", title="New Year party"),
        True,
        (),
    )


async def test_a_failed_welcome_note_still_welcomes_the_newcomer(
    desk: Desk, gateway: McpGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    """She HAS joined: "something went wrong" would mean no welcome, no buttons."""
    # Arrange
    _, _, code = await _owner_party_with_invite(desk, gateway)
    real_add_many = desk.history.add_many

    async def broken_for_dana(turns: Any) -> None:
        if any(turn.chat_id == DANA for turn in turns):
            raise RuntimeError("database gone")
        await real_add_many(turns)

    monkeypatch.setattr(desk.history, "add_many", broken_for_dana)

    # Act
    joined = await _sign_up(desk, DANA, "Dana", code)

    # Assert - welcomed with the buttons; the host is still told
    with check:
        assert (joined.text, joined.menu) == (
            EN.joined.format(name="Dana", title="New Year party"),
            True,
        )
    with check:
        assert joined.notices == (
            Notice(OWNER, EN.notice_joined.format(who="Dana", title="New Year party")),
        )
