"""The host's own buttons (B4g) through the real front desk and eventer-mcp: 🎉 New event
step by step, 🔗 Invite, and 💰 written by the bot. No Claude in any of them."""

import json
from typing import Any

import pytest
from pytest_check import check
from sqlalchemy import Engine

from eventer_agent.agent.texts import EN
from eventer_agent.front import Reply
from eventer_agent.gateway.admin import AdminClient
from eventer_agent.gateway.mcp_client import McpGateway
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

    # Act - buttons and typing mixed, as a person would
    asked = await desk.front.on_text(_george(), EN.menu_new_event)
    await desk.front.on_choice(_george(), "ev:title:0")
    await desk.front.on_choice(_george(), "ev:date:2026-12-31")
    await desk.front.on_text(_george(), "20:30")
    await desk.front.on_choice(_george(), "ev:place:home")
    summary = await desk.front.on_text(_george(), "1,500")
    created = await desk.front.on_choice(_george(), "ev:confirm:ok")

    # Assert - the event as answered; the host's menu; no Claude at all
    with check:
        assert (asked.text, asked.choices[0][0]) == (
            EN.ev_ask_title,
            ("🎄 New Year party", "ev:title:0"),
        )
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
    await desk.front.on_text(_george(), EN.menu_new_event)
    await desk.front.on_text(_george(), "Birthday")

    # Act
    wrong = await desk.front.on_text(_george(), "next week")
    right = await desk.front.on_text(_george(), "31.12")

    # Assert - what was wrong, then the date question again; then the next step
    with check:
        assert wrong.text == f"{EN.ev_bad_date}\n\n{EN.ev_ask_date}"
    with check:
        assert right.text == EN.ev_ask_time


async def test_cancel_drops_the_draft_and_the_next_message_goes_to_claude(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange
    desk = _desk(agent_db, admin, gateway, ScriptedClaude([says("Hi!")]))
    await _sign_up(desk, OWNER, "George")
    await desk.front.on_text(_george(), EN.menu_new_event)

    # Act
    cancelled = await desk.front.on_choice(_george(), "ev:title:x")
    later = await desk.front.on_text(_george(), "hello")

    # Assert
    assert (cancelled.text, later.text, len(desk.claude.requests)) == (
        EN.ev_cancelled,
        "Hi!",
        1,
    )


async def test_another_button_ends_the_draft(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange
    desk = _desk(agent_db, admin, gateway, ScriptedClaude([says("The list is empty.")]))
    await _sign_up(desk, OWNER, "George")
    await desk.front.on_text(_george(), EN.menu_new_event)

    # Act - 🛒 mid-way: the list (Claude), not a title called "🛒 List"
    reply = await desk.front.on_text(_george(), EN.menu_list)
    old = await desk.front.on_choice(_george(), "ev:title:0")

    # Assert
    assert (reply.text, old.text) == ("The list is empty.", EN.ev_old_question)


async def test_an_old_steps_button_is_refused(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange - the title is answered; its buttons are still on screen
    desk = _desk(agent_db, admin, gateway)
    await _sign_up(desk, OWNER, "George")
    await desk.front.on_text(_george(), EN.menu_new_event)
    await desk.front.on_choice(_george(), "ev:title:1")

    # Act
    again = await desk.front.on_choice(_george(), "ev:title:2")

    # Assert - the title stays "Birthday"
    assert again.text == EN.ev_old_question


# --- 🔗 Invite -------------------------------------------------------------------------


async def test_invite_makes_a_link_with_the_share_button(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange
    desk = _desk(agent_db, admin, gateway, bot_username=BOT)
    await _owner_with_event(desk, gateway)

    # Act
    reply = await desk.front.on_text(_george(), EN.menu_invite)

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
    asked = await desk.front.on_text(_george(), EN.menu_invite)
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
    invite = await desk.front.on_text(_visitor(DANA), EN.menu_invite)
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
            "💰 New Year party\n"
            "Expenses:\n"
            "• Pizza — ₪200 — George\n"
            "Total: ₪200\n"
            "\n"
            "Already paid back:\n"
            "• Dana → George ₪70\n"
            "\n"
            "Who pays whom:\n"
            "• Dana → George ₪30"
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

    assert reply.text == f"💰 New Year party\n{EN.money_no_expenses}"
