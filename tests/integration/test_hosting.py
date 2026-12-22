"""The host's own buttons (B4g) through the real front desk and eventer-mcp: 🎉 New event
step by step, 🔗 Invite, and 💰 written by the bot. No Claude in any of them."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import date
from typing import Any

import anyio
import httpx2
import pytest
from pytest_check import check
from sqlalchemy import Engine

from eventer_agent.agent.texts import EN
from eventer_agent.front import Reply
from eventer_agent.gateway.admin import AdminClient
from eventer_agent.gateway.mcp_client import McpGateway, McpSession, ToolOutcome
from eventer_agent.hosting import new_event
from eventer_agent.hosting.desk import HostDesk
from eventer_agent.hosting.money import money_view
from eventer_agent.hosting.new_event import DbDrafts
from tests.fakes import ScriptedClaude, says
from tests.integration.test_join import (
    DANA,
    OWNER,
    Desk,
    _desk,
    _owner_and_dana,
    _owner_with_event,
    _sign_up,
    _visitor,
)

pytestmark = pytest.mark.anyio

BOT = "eventer_bot"


async def _events(gateway: McpGateway, token: str) -> list[dict[str, Any]]:
    async with gateway.connect(token) as mcp:
        listed = json.loads((await mcp.call("list_my_events", {})).text)["events"]
        return [
            json.loads((await mcp.call("get_event", {"event_id": e["id"]})).text)["event"]
            for e in listed
        ]


async def _token(desk: Desk, user_id: int) -> str:
    account = await desk.accounts.account_for(user_id)
    assert account is not None
    return account.token


def _george() -> Any:
    return _visitor(OWNER, "George")


# --- 🎉 New event ----------------------------------------------------------------------


async def test_new_event_step_by_step_makes_the_event(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange
    desk = _desk(agent_db, admin, gateway)
    await _sign_up(desk, OWNER, "George")

    # Act - /newevent, then taps (a tap sends the button's text) and typing mixed
    asked = await desk.front.on_new_event(_george())
    when = await desk.front.on_text(_george(), "🎄 New Year party")
    await desk.front.on_text(_george(), "31.12")
    await desk.front.on_text(_george(), "20:30")
    await desk.front.on_text(_george(), EN.ev_at_home)
    summary = await desk.front.on_text(_george(), "1,500")
    created = await desk.front.on_text(_george(), EN.ev_create)

    # Assert - typed with an example; the event as answered; the menu back; no Claude
    with check:
        assert (asked.text, asked.keyboard, asked.hint) == (
            EN.ev_ask_title,
            (EN.ev_presets, (EN.ev_skip, EN.ev_cancel)),
            EN.ev_hint_title,
        )
    with check:
        assert (when.keyboard, when.hint) == (((EN.ev_cancel,),), EN.ev_hint_date)
    with check:
        assert summary.text == EN.ev_confirm.format(
            summary="🎉 New Year party\n📅 Thu 31.12.2026\n🕗 20:30\n📍 At my place\n💵 ₪1,500"
        )
    with check:
        assert created == Reply(EN.ev_created.format(title="New Year party"), menu=True, host=True)
    events = await _events(gateway, await _token(desk, OWNER))
    with check:
        assert [
            (e["title"], e["date"], e["location"], e["budget"], e["notes"]) for e in events
        ] == [("New Year party", "2026-12-31", "At my place", "₪1,500.00", "Starts at 20:30")]
    with check:
        assert desk.claude.requests == []


async def test_a_bad_answer_asks_the_same_step_again(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange
    desk = _desk(agent_db, admin, gateway)
    await _sign_up(desk, OWNER, "George")
    await desk.front.on_new_event(_george())
    await desk.front.on_text(_george(), "Birthday")

    # Act
    wrong = await desk.front.on_text(_george(), "next week")
    right = await desk.front.on_text(_george(), "31.12")

    # Assert - what was wrong, then the date question again; then the next step
    with check:
        assert (wrong.text, wrong.hint) == (
            f"{EN.ev_bad_date}\n\n{EN.ev_ask_date}",
            EN.ev_hint_date,
        )
    with check:
        assert right.text == EN.ev_ask_time


async def test_cancel_brings_the_menu_back_and_the_next_message_goes_to_claude(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange
    desk = _desk(agent_db, admin, gateway, ScriptedClaude([says("Hi!")]))
    await _sign_up(desk, OWNER, "George")
    await desk.front.on_new_event(_george())

    # Act
    cancelled = await desk.front.on_text(_george(), EN.ev_cancel)
    later = await desk.front.on_text(_george(), "hello")

    # Assert
    assert (cancelled, later.text, len(desk.claude.requests)) == (
        Reply(EN.ev_cancelled, menu=True, host=True),
        "Hi!",
        1,
    )


async def test_a_menu_button_or_start_ends_the_draft(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange
    desk = _desk(agent_db, admin, gateway, ScriptedClaude([says("The list is empty."), says("ok")]))
    await _sign_up(desk, OWNER, "George")
    await desk.front.on_new_event(_george())

    # Act - 🛒 mid-way: the list (Claude), not a title called "🛒 List"
    listed = await desk.front.on_text(_george(), EN.menu_list)
    await desk.front.on_new_event(_george())
    await desk.front.on_start(_george(), None)
    after_start = await desk.front.on_text(_george(), EN.ev_skip)

    # Assert - after /start, "⏭ Skip" answers no step any more: "nothing open" + the menu
    with check:
        assert listed.text == "The list is empty."
    with check:
        assert (len(desk.claude.requests), after_start.text, after_start.menu) == (
            1,
            EN.ev_nothing_open,
            True,
        )


async def test_newevent_without_an_account_is_not_open(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    desk = _desk(agent_db, admin, gateway)

    reply = await desk.front.on_new_event(_visitor(DANA))

    assert reply == Reply(EN.not_open.format(user_id=DANA))


# --- 🔗 Invite -------------------------------------------------------------------------


async def test_invite_makes_a_link_with_the_share_button(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange
    desk = _desk(agent_db, admin, gateway, bot_username=BOT)
    await _owner_with_event(desk, gateway)

    # Act
    reply = await desk.front.on_invite(_george())

    # Assert - a real code (it joins), a 📤 button for exactly that link
    link = reply.text.split("\n")[1]
    code = link.rsplit("=", 1)[1]
    with check:
        assert reply.text == EN.inv_ready.format(title="New Year party", link=link)
    with check:
        assert link.startswith(f"https://t.me/{BOT}?start=") and len(code) == 8
    with check:
        assert reply.link_button is not None and code in reply.link_button[1]
    joined = await _sign_up(desk, DANA, "Dana", code)
    with check:
        assert "New Year party" in joined.text


async def test_invite_asks_which_event_when_there_are_two(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange - two parties
    desk = _desk(agent_db, admin, gateway, bot_username=BOT)
    token, first = await _owner_with_event(desk, gateway)
    async with gateway.connect(token) as mcp:
        second = json.loads(
            (await mcp.call("create_event", {"title": "BBQ", "date": "2027-01-15"})).text
        )["event"]["id"]

    # Act
    asked = await desk.front.on_invite(_george())
    tapped = await desk.front.on_choice(_george(), f"inv:{second}")

    # Assert
    with check:
        assert (asked.text, [row[0][1] for row in asked.choices]) == (
            EN.inv_pick,
            [f"inv:{first}", f"inv:{second}"],
        )
    with check:
        assert tapped.text.startswith("Invite link for BBQ:")


async def test_a_guest_who_hosts_nothing_gets_no_invite_and_no_host_buttons(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange - Dana is a guest in George's party
    desk = _desk(agent_db, admin, gateway, bot_username=BOT)
    await _owner_and_dana(desk, gateway)

    # Act
    invite = await desk.front.on_invite(_visitor(DANA))
    hello = await desk.front.on_start(_visitor(DANA), None)
    tapped = await desk.front.on_choice(_visitor(DANA), "inv:evt_notmine")

    # Assert
    assert (invite.text, hello.host, tapped.text) == (EN.inv_none, False, EN.inv_none)


# --- 💰 written by the bot ---------------------------------------------------------------


async def test_money_shows_the_servers_numbers_without_claude(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange - George paid pizza 200 for both; Dana paid him back 70
    desk = _desk(agent_db, admin, gateway)
    token, event_id, dana_id = await _owner_and_dana(desk, gateway)
    calls_before = len(desk.claude.requests)
    async with gateway.connect(token) as mcp:
        await mcp.call("add_expense", {"event_id": event_id, "amount": 200, "description": "Pizza"})
    async with gateway.connect(await _token(desk, DANA)) as mcp:
        george = next(
            g["user_id"]
            for g in json.loads((await mcp.call("list_guests", {"event_id": event_id})).text)[
                "guests"
            ]
            if g["display_name"] == "George"
        )
        await mcp.call("record_payment", {"event_id": event_id, "amount": 70, "to_user": george})

    # Act
    reply = await desk.front.on_text(_visitor(DANA), EN.menu_money)

    # Assert
    with check:
        assert reply.text == (
            "\u200e💰 New Year party\n"
            "Expenses:\n"
            "\u200e• Pizza — ₪200, paid by George\n"
            "Total: ₪200\n"
            "\n"
            "Already paid back:\n"
            "\u200e• Dana paid George ₪70\n"
            "\n"
            "Who pays whom:\n"
            "\u200e• Dana pays George ₪30"
        )
    with check:
        assert len(desk.claude.requests) == calls_before
    with check:
        assert dana_id


async def test_money_without_expenses_says_how_to_add_one(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    desk = _desk(agent_db, admin, gateway)
    await _owner_with_event(desk, gateway)

    reply = await desk.front.on_text(_george(), EN.menu_money)

    assert reply.text == f"\u200e💰 New Year party\n{EN.money_no_expenses}"


# --- review fixes (PR #19) ---------------------------------------------------------------


class LosesCreate(McpGateway):
    """create_event HAPPENS on the server, but its answer never arrives (every time)."""

    def __init__(self, real: McpGateway) -> None:
        self._real = real

    @asynccontextmanager
    async def connect(self, token: str) -> AsyncIterator[Any]:
        async with self._real.connect(token) as session:
            yield _LosesCreateAnswer(session)


class _LosesCreateAnswer:
    def __init__(self, session: McpSession) -> None:
        self._session = session

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        outcome = await self._session.call(name, arguments)
        if name == "create_event":
            raise httpx2.ReadTimeout("the answer was lost")
        return outcome


async def _to_create(desk: Desk) -> None:
    """George's draft, every step answered: one tap from ✅ Create."""
    await desk.front.on_new_event(_george())
    for answer in ("BBQ", "31.12", EN.ev_skip, EN.ev_skip, EN.ev_skip):
        await desk.front.on_text(_george(), answer)


async def test_a_lost_answer_to_create_never_makes_the_event_twice(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """Review: the draft stayed at Create after a dropped connection, so a second tap made
    a second event. Now it's marked sent BEFORE the call, and no answer = "it MAY be made"."""
    # Arrange - George signs up on the real gateway; the desk's create answers get lost
    desk = _desk(
        agent_db, admin, gateway, ScriptedClaude([says("ok")]), join_gateway=LosesCreate(gateway)
    )
    await _sign_up(desk, OWNER, "George")
    await _to_create(desk)

    # Act - Create, then Create again
    first = await desk.front.on_text(_george(), EN.ev_create)
    second = await desk.front.on_text(_george(), EN.ev_create)

    # Assert - "may have been made", never "try again"; ONE event on the server
    with check:
        assert first == Reply(EN.ev_maybe_created, menu=True, host=True)
    with check:  # no draft any more: the second tap makes nothing
        assert second.text == EN.ev_nothing_open
    with check:
        assert [e["title"] for e in await _events(gateway, await _token(desk, OWNER))] == ["BBQ"]


async def test_a_draft_cut_off_while_sent_says_it_may_be_made(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange - a restart cut Create off: the draft is left "sent"
    desk = _desk(agent_db, admin, gateway)
    await _sign_up(desk, OWNER, "George")
    await _to_create(desk)
    drafts = DbDrafts(agent_db)
    draft = await drafts.get(OWNER, OWNER)
    assert draft is not None
    await drafts.save(replace(draft, step="sent"))

    # Act
    reply = await desk.front.on_text(_george(), EN.ev_create)

    # Assert - nothing made again; the draft is gone
    with check:
        assert reply.text == EN.ev_maybe_created
    with check:
        assert await _events(gateway, await _token(desk, OWNER)) == []
    with check:
        assert await drafts.get(OWNER, OWNER) is None


async def test_a_question_ends_an_open_draft(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """Review: a forgotten draft made "who brings cola?" the event's title."""
    # Arrange
    desk = _desk(agent_db, admin, gateway, ScriptedClaude([says("Dana brings cola.")]))
    await _sign_up(desk, OWNER, "George")
    await desk.front.on_new_event(_george())

    # Act
    reply = await desk.front.on_text(_george(), "who brings cola?")

    # Assert - and the reply brings the menu back (the step keyboard was on screen)
    assert (reply.text, reply.menu, await DbDrafts(agent_db).get(OWNER, OWNER)) == (
        "Dana brings cola.",
        True,
        None,
    )


async def test_a_draft_is_one_persons_even_in_the_same_chat(agent_db: Engine) -> None:
    """Review: keyed by chat alone, anyone's text in a group (B3) would answer it."""
    # Arrange
    drafts = DbDrafts(agent_db)
    await drafts.save(new_event.start(chat_id=-100, user_id=OWNER, lang="en"))

    # Act + Assert
    with check:
        assert await drafts.get(-100, DANA) is None
    with check:
        assert (await drafts.get(-100, OWNER)) is not None
    await drafts.forget(OWNER)
    with check:
        assert await drafts.get(-100, OWNER) is None


def test_hebrew_money_lines_say_the_direction_in_words() -> None:
    """Review: "• סקמ → הנד" shows the arrow the other way round in a Hebrew line."""
    # Arrange
    spent = {
        "expenses": [{"description": "פיצה", "amount": "₪200.00", "paid_by": "דנה"}],
        "payments": [{"from_name": "מקס", "to_name": "דנה", "amount": "₪50.00"}],
        "total": "₪200.00",
    }
    settle = {"transfers": [{"payer": "מקס", "payee": "דנה", "amount": "₪50.00"}]}

    # Act
    view = money_view("מסיבה", spent, settle, "he")

    # Assert - no arrow; who pays / who gets it named; every line starts right to left
    lines = view.split("\n")
    with check:
        assert "→" not in view and "←" not in view
    with check:
        assert lines[-1] == "\u200f• משלם/ת: מקס, מקבל/ת: דנה, ₪50"
    with check:
        assert all(line.startswith("\u200f") for line in lines if line.startswith(("\u200f", "•")))


async def test_a_refused_event_is_left_out_of_money_not_the_whole_answer(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange - two events; the server refuses the second one's expenses
    desk = _desk(agent_db, admin, gateway, join_gateway=RefusesExpensesOf("BBQ", gateway))
    token, _ = await _owner_with_event(desk, gateway)
    async with gateway.connect(token) as mcp:
        await mcp.call("create_event", {"title": "BBQ", "date": "2027-01-15"})

    # Act
    reply = await desk.front.on_text(_george(), EN.menu_money)

    # Assert - the good one is there, the refused one left out
    with check:
        assert "New Year party" in reply.text
    with check:
        assert "BBQ" not in reply.text


class RefusesExpensesOf(McpGateway):
    """The real server, but list_expenses of the event called `title` is refused."""

    def __init__(self, title: str, real: McpGateway) -> None:
        self.title, self._real = title, real
        self.ids: set[str] = set()  # learned from list_my_events (connections differ)

    @asynccontextmanager
    async def connect(self, token: str) -> AsyncIterator[Any]:
        async with self._real.connect(token) as session:
            yield _Refuses(self, session)


class _Refuses:
    def __init__(self, owner: RefusesExpensesOf, session: McpSession) -> None:
        self._owner, self._session = owner, session

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        outcome = await self._session.call(name, arguments)
        if name == "list_my_events":
            events = json.loads(outcome.text)["events"]
            self._owner.ids |= {e["id"] for e in events if e["title"] == self._owner.title}
        if name == "list_expenses" and arguments.get("event_id") in self._owner.ids:
            return ToolOutcome(text="refused", is_error=True)
        return outcome


class _Listed:
    """A fake session: three events out of order, every money call answered empty."""

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        if name == "list_my_events":
            events = [
                {"id": f"evt_{d}", "title": f"T{d}", "date": d, "my_role": "guest"}
                for d in ("2026-01-01", "2027-01-15", "2026-12-31")
            ]
            return ToolOutcome(json.dumps({"events": events}), False)
        if name == "settle_up":
            return ToolOutcome(json.dumps({"transfers": []}), False)
        return ToolOutcome(json.dumps({"expenses": [], "payments": [], "total": "₪0.00"}), False)


class ListedGateway(McpGateway):
    def __init__(self) -> None:
        pass

    @asynccontextmanager
    async def connect(self, token: str) -> AsyncIterator[Any]:
        yield _Listed()


async def test_money_shows_coming_events_first_then_past_ones() -> None:
    # Act
    view = await HostDesk(ListedGateway()).money("tok", "en", date(2026, 12, 12))

    # Assert - Dec 31, then Jan 15, then the past one
    assert view is not None
    titles = [line.split("💰 ")[1] for line in view.split("\n") if "💰" in line]
    assert titles == ["T2026-12-31", "T2027-01-15", "T2026-01-01"]


class SeesTheDraft(McpGateway):
    """Records the draft's step at the moment create_event goes out."""

    def __init__(self, real: McpGateway, drafts: DbDrafts) -> None:
        self._real, self.drafts = real, drafts
        self.step_when_sent: str | None = None

    @asynccontextmanager
    async def connect(self, token: str) -> AsyncIterator[Any]:
        async with self._real.connect(token) as session:
            yield _SeesTheDraft(self, session)


class _SeesTheDraft:
    def __init__(self, owner: SeesTheDraft, session: McpSession) -> None:
        self._owner, self._session = owner, session

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        if name == "create_event":
            draft = await self._owner.drafts.get(OWNER, OWNER)
            self._owner.step_when_sent = draft.step if draft else None
        return await self._session.call(name, arguments)


async def test_the_draft_is_marked_sent_before_create_goes_out(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """A restart during the call must find "sent", never "confirm" (it could make it twice)."""
    # Arrange
    seen = SeesTheDraft(gateway, DbDrafts(agent_db))
    desk = _desk(agent_db, admin, gateway, join_gateway=seen)
    await _sign_up(desk, OWNER, "George")
    await _to_create(desk)

    # Act
    created = await desk.front.on_text(_george(), EN.ev_create)

    # Assert
    assert (seen.step_when_sent, created.text) == ("sent", EN.ev_created.format(title="BBQ"))


class SlowCreate(McpGateway):
    """create_event is SAVED on the server, then the answer takes far too long."""

    def __init__(self, real: McpGateway) -> None:
        self._real = real

    @asynccontextmanager
    async def connect(self, token: str) -> AsyncIterator[Any]:
        async with self._real.connect(token) as session:
            yield _SlowCreate(session)


class _SlowCreate:
    def __init__(self, session: McpSession) -> None:
        self._session = session

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        outcome = await self._session.call(name, arguments)
        if name == "create_event":
            await anyio.sleep(60)
        return outcome


async def test_a_slow_create_says_it_may_be_made_never_try_again(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """Review: the answer's time limit cancels with a BaseException, which went past
    "unknown" to "took too long - try again" (and a second /newevent made it twice)."""
    # Arrange - a 3 s answer limit; the server saves the event, then hangs
    desk = _desk(agent_db, admin, gateway, join_gateway=SlowCreate(gateway), timeout=3.0)
    await _sign_up(desk, OWNER, "George")
    await _to_create(desk)

    # Act
    created = await desk.front.on_text(_george(), EN.ev_create)

    # Assert - "it MAY be made", one event, no draft left to make it again
    with check:
        assert created == Reply(EN.ev_maybe_created, menu=True, host=True)
    with check:
        assert [e["title"] for e in await _events(gateway, await _token(desk, OWNER))] == ["BBQ"]
    with check:
        assert await DbDrafts(agent_db).get(OWNER, OWNER) is None


async def test_newevent_after_a_cut_off_create_warns_first(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange - a draft left "sent" (its Create was cut off)
    desk = _desk(agent_db, admin, gateway)
    await _sign_up(desk, OWNER, "George")
    await _to_create(desk)
    drafts = DbDrafts(agent_db)
    draft = await drafts.get(OWNER, OWNER)
    assert draft is not None
    await drafts.save(replace(draft, step="sent"))

    # Act
    warned = await desk.front.on_new_event(_george())
    fresh = await desk.front.on_new_event(_george())

    # Assert - the warning isn't lost; the next /newevent starts over
    assert (warned.text, fresh.text) == (EN.ev_maybe_created, EN.ev_ask_title)


async def test_a_step_button_without_an_open_draft_brings_the_menu_back(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """Review: after the draft expired, ✖️ Cancel went to Claude (a daily message)."""
    # Arrange
    desk = _desk(agent_db, admin, gateway)
    await _sign_up(desk, OWNER, "George")

    # Act
    reply = await desk.front.on_text(_george(), EN.ev_cancel)

    # Assert
    assert (reply, desk.claude.requests) == (
        Reply(EN.ev_nothing_open, menu=True, host=True),
        [],
    )


async def test_a_question_over_a_sent_draft_still_gets_the_warning(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """Review: a "?" (or a command) dropped a draft left "sent" without its warning."""
    # Arrange
    desk = _desk(agent_db, admin, gateway)
    await _sign_up(desk, OWNER, "George")
    await _to_create(desk)
    drafts = DbDrafts(agent_db)
    draft = await drafts.get(OWNER, OWNER)
    assert draft is not None
    await drafts.save(replace(draft, step="sent"))

    # Act
    reply = await desk.front.on_text(_george(), "is it made?")

    # Assert
    assert (reply.text, desk.claude.requests) == (EN.ev_maybe_created, [])
