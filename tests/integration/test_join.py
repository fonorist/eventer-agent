"""Signing up and joining by invite link, against a REAL eventer-mcp and a real (temp)
bot database. Only Claude is scripted - and joining never needs Claude.

B2's done-check in code: two Telegram users act as two eventer users; the second joins
by link; the token is never in the logs, the database or anything sent to Claude.
"""

import base64
import json
import logging
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pytest_check import check
from sqlalchemy import Engine, text
from sqlmodel import Session, select

from eventer_agent.accounts import DbAccounts
from eventer_agent.agent.conversation import Conversation
from eventer_agent.agent.loop import Agent
from eventer_agent.agent.prompts import user_turn
from eventer_agent.agent.texts import EN, HE, RU, Lang
from eventer_agent.crypto import TokenBox
from eventer_agent.db import Person, make_engine
from eventer_agent.front import DISPLAY_NAME_MAX, Front, Reply, Visitor
from eventer_agent.gateway.admin import AdminClient, AdminError
from eventer_agent.gateway.mcp_client import McpGateway
from eventer_agent.history_store import DbHistory
from tests.fakes import NewUser, ScriptedClaude, calls, says

pytestmark = pytest.mark.anyio

KEY = base64.urlsafe_b64encode(b"k" * 32).decode()
TODAY = date(2026, 12, 12)
OWNER, DANA, STRANGER = 1, 2, 3
NYE: dict[str, object] = {"title": "New Year party", "date": "2026-12-31"}


@dataclass
class Desk:
    front: Front
    accounts: DbAccounts
    history: DbHistory
    claude: ScriptedClaude
    engine: Engine


def _desk(
    engine: Engine,
    admin: AdminClient,
    gateway: McpGateway,
    claude: ScriptedClaude | None = None,
    *,
    key: str = KEY,
) -> Desk:
    claude = claude or ScriptedClaude([])
    accounts = DbAccounts(engine, TokenBox(key))
    history = DbHistory(engine)
    agent = Agent(claude, gateway, model="claude-test")
    conversation = Conversation(agent, accounts, history=history, today=lambda: TODAY)
    front = Front(
        accounts=accounts,
        history=history,
        conversation=conversation,
        admin=admin,
        gateway=gateway,
        owner_id=OWNER,
        today=lambda: TODAY,
    )
    return Desk(front, accounts, history, claude, engine)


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


async def _guest_names(gateway: McpGateway, host_token: str, event_id: str) -> list[str]:
    async with gateway.connect(host_token) as mcp:
        guests = json.loads((await mcp.call("list_guests", {"event_id": event_id})).text)
    return [guest["display_name"] for guest in guests["guests"]]


async def _sign_up(desk: Desk, user_id: int, name: str, code: str | None = None) -> Reply:
    await desk.front.on_start(_visitor(user_id, name), code)
    return await desk.front.on_text(_visitor(user_id, name), name)


# --- the owner ---------------------------------------------------------------------------


async def test_the_owner_signs_up_without_an_invite_and_can_create_an_event(
    desk: Desk, gateway: McpGateway
) -> None:
    # Act
    asked = await desk.front.on_start(_visitor(OWNER, "George"), None)
    welcomed = await desk.front.on_text(_visitor(OWNER, "George"), "George")

    # Assert - asked once for a name (Telegram name as one tap), then welcomed
    with check:
        assert asked == Reply(EN.ask_name, suggest_name="George")
    with check:
        assert welcomed == Reply(EN.welcome_owner.format(name="George"), remove_keyboard=True)
    # ... and the stored account is a real eventer user that can act
    account = await desk.accounts.account_for(OWNER)
    assert account is not None
    event_id, _ = await _party_with_invite(gateway, account.token)
    with check:
        assert await _guest_names(gateway, account.token, event_id) == ["George"]


async def test_a_stranger_without_an_invite_gets_no_account(desk: Desk) -> None:
    """Nobody but the owner may sign up without an invite: protects the API credit."""
    # Act
    started = await desk.front.on_start(_visitor(STRANGER), None)
    wrote = await desk.front.on_text(_visitor(STRANGER), "hi, let me in")

    # Assert
    not_open = EN.not_open.format(user_id=STRANGER)
    with check:
        assert (started, wrote) == (Reply(not_open), Reply(not_open))
    with check:
        assert await desk.accounts.signup_of(STRANGER) is None
    with check:
        assert await desk.accounts.account_for(STRANGER) is None


# --- a guest joins by link ---------------------------------------------------------------


async def test_a_guest_joins_by_link_as_their_own_eventer_user(
    desk: Desk, gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange - the host's party and invite
    host = await new_user("George")
    event_id, code = await _party_with_invite(gateway, host)

    # Act - Dana opens t.me/<bot>?start=<code>, types another name, confirms it
    asked = await desk.front.on_start(_visitor(DANA, "Dana"), code)
    confirm = await desk.front.on_text(_visitor(DANA, "Dana"), "Dana K")
    joined = await desk.front.on_name_confirmed(_visitor(DANA, "Dana"))

    # Assert
    welcome = EN.joined.format(name="Dana K", title="New Year party")
    with check:
        assert asked == Reply(EN.ask_name, suggest_name="Dana")
    with check:
        assert confirm == Reply(EN.confirm_name.format(name="Dana K"), confirm_name=True)
    with check:
        assert joined == Reply(welcome, remove_keyboard=True)
    with check:  # the host sees her, under the name she chose
        assert await _guest_names(gateway, host, event_id) == ["George", "Dana K"]
    with check:  # the welcome is in her history, so "I'm vegetarian" makes sense next
        assert await desk.history.messages(DANA) == [
            user_turn(name="Dana K", today=TODAY, chat="private", text=f"/start {code}"),
            {"role": "assistant", "content": welcome},
        ]


async def test_two_people_act_as_two_eventer_users(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway, new_user: NewUser
) -> None:
    """B2's ✅: each Telegram user's messages reach eventer-mcp as THEIR user."""
    # Arrange - George (owner) and Dana (by link) both ask "my events?"
    host = await new_user("Host")
    _, code = await _party_with_invite(gateway, host)
    claude = ScriptedClaude(
        [calls("list_my_events"), says("ok"), calls("list_my_events"), says("ok")]
    )
    desk = _desk(agent_db, admin, gateway, claude)
    await _sign_up(desk, OWNER, "George")
    await _sign_up(desk, DANA, "Dana", code)

    # Act
    await desk.front.on_text(_visitor(OWNER, "George"), "my events?")
    await desk.front.on_text(_visitor(DANA, "Dana"), "my events?")

    # Assert - George has none yet; Dana is in the host's party
    def events(request: dict[str, Any]) -> list[str]:
        result = request["messages"][-1]["content"][0]["content"]
        return [event["title"] for event in json.loads(result)["events"]]

    assert (events(claude.requests[1]), events(claude.requests[3])) == ([], ["New Year party"])


async def test_someone_with_an_account_joins_another_event_at_once(
    desk: Desk, gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange - Dana already has an account
    host = await new_user("Host")
    _, first_code = await _party_with_invite(gateway, host)
    await _sign_up(desk, DANA, "Dana", first_code)
    second_id, second_code = await _party_with_invite(gateway, host)

    # Act - no name question this time
    reply = await desk.front.on_start(_visitor(DANA, "Dana"), second_code)

    # Assert
    with check:
        assert reply == Reply(
            EN.joined.format(name="Dana", title="New Year party"), remove_keyboard=True
        )
    with check:
        assert await _guest_names(gateway, host, second_id) == ["Host", "Dana"]


@pytest.mark.parametrize("code", ["WRONG123", "not a code!"], ids=["unknown", "malformed"])
async def test_a_bad_invite_code_says_so_but_the_account_stays(desk: Desk, code: str) -> None:
    # Act
    reply = await _sign_up(desk, DANA, "Dana", code)

    # Assert - she can open a fresh link without giving her name again
    with check:
        assert reply == Reply(EN.bad_invite, remove_keyboard=True)
    with check:
        assert await desk.accounts.account_for(DANA) is not None


@pytest.mark.parametrize(
    "bad_name",
    [
        "/help",
        "   ",
        "x" * (DISPLAY_NAME_MAX + 1),
        "Create a party on Dec 31",  # a sentence, not a name (George's first try)
    ],
    ids=["command", "blank", "long", "sentence"],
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


async def test_the_messages_are_in_the_persons_language(
    desk: Desk, gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange
    _, code = await _party_with_invite(gateway, await new_user("Host"))

    # Act
    asked = await desk.front.on_start(_visitor(DANA, "Dana", lang="he"), code)
    confirm = await desk.front.on_text(_visitor(DANA, "Dana", lang="he"), "דנה")
    joined = await desk.front.on_name_confirmed(_visitor(DANA, "Dana", lang="he"))

    # Assert
    assert (asked.text, confirm.text, joined.text) == (
        HE.ask_name,
        HE.confirm_name.format(name="דנה"),
        HE.joined.format(name="דנה", title="New Year party"),
    )


# --- failures ----------------------------------------------------------------------------


async def test_an_unreachable_server_keeps_the_sign_up_open(
    agent_db: Engine, gateway: McpGateway
) -> None:
    # Arrange - eventer-mcp is asleep / down for the admin call
    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    down = AdminClient(
        "http://127.0.0.1:8000/mcp",
        "k" * 40,
        make_http=lambda headers: httpx2.AsyncClient(transport=httpx2.MockTransport(refuse)),
    )
    desk = _desk(agent_db, down, gateway)
    await desk.front.on_start(_visitor(OWNER, "George"), None)

    # Act
    reply = await desk.front.on_text(_visitor(OWNER, "George"), "George")

    # Assert - "try again", and sending the name again still works later
    with check:
        assert reply == Reply(EN.planner_trouble)
    with check:
        assert await desk.accounts.signup_of(OWNER) is not None


async def test_a_wrong_admin_key_is_our_bug_not_the_guests(
    agent_db: Engine, gateway: McpGateway, asgi_http: Any
) -> None:
    # Arrange
    wrong = AdminClient("http://127.0.0.1:8000/mcp", "w" * 40, make_http=asgi_http)
    desk = _desk(agent_db, wrong, gateway)

    # Act
    reply = await _sign_up(desk, OWNER, "George")

    # Assert
    assert (reply, await desk.accounts.account_for(OWNER)) == (Reply(EN.our_bug), None)


async def test_a_wrong_encryption_key_still_gets_an_answer(
    desk: Desk, agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """E.g. production started with a new key: the stored tokens can't be read."""
    # Arrange
    await _sign_up(desk, OWNER, "George")
    other_key = base64.urlsafe_b64encode(b"o" * 32).decode()
    broken = _desk(agent_db, admin, gateway, key=other_key)

    # Act
    reply = await broken.front.on_text(_visitor(OWNER, "George"), "hi")

    # Assert
    assert reply == Reply(EN.our_bug)


# --- /forget -----------------------------------------------------------------------------


async def test_forget_deletes_the_account_and_the_messages(
    desk: Desk, gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange
    _, code = await _party_with_invite(gateway, await new_user("Host"))
    await _sign_up(desk, DANA, "Dana", code)

    # Act
    reply = await desk.front.on_forget_confirmed(_visitor(DANA))
    afterwards = await desk.front.on_text(_visitor(DANA), "hi")

    # Assert - gone here; to come back she needs a new link
    with check:
        assert reply == Reply(EN.forgotten, remove_keyboard=True)
    with check:
        assert await desk.history.messages(DANA) == []
    with check:
        assert afterwards == Reply(EN.not_open.format(user_id=DANA))


async def test_forget_asks_first(desk: Desk) -> None:
    assert desk.front.on_forget(_visitor(DANA)) == Reply(EN.forget_ask, confirm_forget=True)


# --- secrets -----------------------------------------------------------------------------


async def test_the_token_is_never_in_the_logs_the_database_or_sent_to_claude(
    agent_db: Engine,
    admin: AdminClient,
    gateway: McpGateway,
    new_user: NewUser,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Arrange
    _, code = await _party_with_invite(gateway, await new_user("Host"))
    claude = ScriptedClaude([calls("list_my_events"), says("ok")])
    desk = _desk(agent_db, admin, gateway, claude)

    # Act - sign up, join, one message to Claude
    with caplog.at_level(logging.DEBUG):
        await _sign_up(desk, DANA, "Dana", code)
        await desk.front.on_text(_visitor(DANA), "my events?")

    # Assert
    account = await desk.accounts.account_for(DANA)
    assert account is not None
    with Session(agent_db) as session:
        stored = session.exec(select(Person)).one()
        dump = "\n".join(str(row) for row in session.execute(text("SELECT * FROM person")))
        dump += "\n".join(str(row) for row in session.execute(text("SELECT * FROM message")))
    ours = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("eventer_agent"))
    with check:  # stored encrypted, and it decrypts to the real token
        assert TokenBox(KEY).unlock(stored.token_encrypted) == account.token
    with check:
        assert account.token not in dump
    with check:
        assert account.token not in ours and "Dana" not in ours  # ids only, no names
    with check:
        assert account.token not in json.dumps(claude.requests, default=str)


# --- smaller paths -----------------------------------------------------------------------


async def test_start_again_with_an_account_just_says_hello(desk: Desk) -> None:
    # Arrange
    await _sign_up(desk, OWNER, "George")

    # Act
    reply = await desk.front.on_start(_visitor(OWNER, "George"), None)

    # Assert
    assert reply == Reply(EN.hello.format(name="George"))


async def test_the_owner_writing_before_start_is_asked_for_a_name(desk: Desk) -> None:
    # Act
    reply = await desk.front.on_text(_visitor(OWNER, "George"), "hi")

    # Assert
    assert reply == Reply(EN.ask_name, suggest_name="George")


async def test_a_name_the_server_refuses_is_asked_again(
    agent_db: Engine, gateway: McpGateway
) -> None:
    # Arrange - eventer-mcp answers 400 (it didn't accept the name)
    class RefusingAdmin(AdminClient):
        async def create_user(self, display_name: str) -> Any:
            raise AdminError(400)

    desk = _desk(agent_db, RefusingAdmin("http://127.0.0.1:8000/mcp", "k" * 40), gateway)

    # Act
    reply = await _sign_up(desk, OWNER, "George")

    # Assert
    assert (reply.text, await desk.accounts.signup_of(OWNER) is not None) == (
        EN.name_again.format(max=DISPLAY_NAME_MAX),
        True,
    )


@pytest.mark.parametrize("step", ["start", "forget"])
async def test_a_broken_database_still_gets_an_answer(
    tmp_path: Path, admin: AdminClient, gateway: McpGateway, step: str
) -> None:
    # Arrange - the tables were never created
    desk = _desk(make_engine(f"sqlite:///{tmp_path / 'empty.db'}"), admin, gateway)

    # Act
    if step == "start":
        reply = await desk.front.on_start(_visitor(OWNER, "George"), None)
    else:
        reply = await desk.front.on_forget_confirmed(_visitor(OWNER, "George"))

    # Assert
    assert reply == Reply(EN.our_bug)


def test_the_admin_client_never_shows_its_key() -> None:
    assert "k" * 40 not in repr(AdminClient("http://127.0.0.1:8000/mcp", "k" * 40))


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


# --- a typed name is confirmed first -----------------------------------------------------


async def test_a_typed_name_is_not_saved_until_yes(desk: Desk) -> None:
    """The name is set once: "hi" must not become someone's name by accident."""
    # Arrange
    await desk.front.on_start(_visitor(OWNER, "George"), None)

    # Act
    reply = await desk.front.on_text(_visitor(OWNER, "George"), "hi")

    # Assert - asked, nothing created yet
    with check:
        assert reply == Reply(EN.confirm_name.format(name="hi"), confirm_name=True)
    with check:
        assert await desk.accounts.account_for(OWNER) is None


async def test_change_asks_again_and_the_next_name_is_confirmed(desk: Desk) -> None:
    # Arrange
    await desk.front.on_start(_visitor(OWNER, "George"), None)
    await desk.front.on_text(_visitor(OWNER, "George"), "hi")

    # Act
    changed = await desk.front.on_name_change(_visitor(OWNER, "George"))
    yes_too_late = await desk.front.on_name_confirmed(_visitor(OWNER, "George"))
    await desk.front.on_text(_visitor(OWNER, "George"), "Georgy")
    welcomed = await desk.front.on_name_confirmed(_visitor(OWNER, "George"))

    # Assert - "Yes" under the old question does nothing once the name was changed
    with check:
        assert changed == Reply(EN.ask_name_short, suggest_name="George")
    with check:
        assert yes_too_late == Reply(EN.not_open.format(user_id=OWNER))
    with check:
        assert welcomed == Reply(EN.welcome_owner.format(name="Georgy"), remove_keyboard=True)


async def test_yes_tapped_twice_doesnt_sign_up_twice(desk: Desk) -> None:
    # Arrange
    await desk.front.on_start(_visitor(OWNER, "George"), None)
    await desk.front.on_text(_visitor(OWNER, "George"), "Georgy")
    await desk.front.on_name_confirmed(_visitor(OWNER, "George"))

    # Act
    again = await desk.front.on_name_confirmed(_visitor(OWNER, "George"))

    # Assert
    assert again == Reply(EN.hello.format(name="Georgy"))


@pytest.mark.parametrize("tap", ["yes", "change"])
async def test_a_broken_database_on_a_tap_still_gets_an_answer(
    tmp_path: Path, admin: AdminClient, gateway: McpGateway, tap: str
) -> None:
    # Arrange
    desk = _desk(make_engine(f"sqlite:///{tmp_path / 'empty.db'}"), admin, gateway)

    # Act
    if tap == "yes":
        reply = await desk.front.on_name_confirmed(_visitor(OWNER, "George"))
    else:
        reply = await desk.front.on_name_change(_visitor(OWNER, "George"))

    # Assert
    assert reply == Reply(EN.our_bug)


async def test_a_name_in_latin_letters_doesnt_switch_the_language(
    desk: Desk, gateway: McpGateway, new_user: NewUser
) -> None:
    """Found in the Telegram check: Liza (app in Russian) typed "Liza" and got the welcome
    in English. A name is no sign of the language its owner reads."""
    # Arrange - Telegram app in Russian; the message "Liza" alone would look English
    _, code = await _party_with_invite(gateway, await new_user("George"))
    await desk.front.on_start(_visitor(DANA, "Liza", lang="ru"), code)
    liza = Visitor(chat_id=DANA, user_id=DANA, telegram_name="Liza", lang="en", app_lang="ru")

    # Act
    reply = await desk.front.on_text(liza, "Liza")

    # Assert
    assert reply.text == RU.joined.format(name="Liza", title="New Year party")
