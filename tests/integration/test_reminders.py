"""B9 daily reminders through the real eventer-mcp and the bot's database: who gets what on
which day, in their language, read with their own token, and never twice."""

import json
from datetime import date
from typing import Any

import pytest
from pytest_check import check
from sqlalchemy import Engine

from eventer_agent.agent.texts import EN, HE
from eventer_agent.gateway.admin import AdminClient
from eventer_agent.gateway.mcp_client import McpGateway
from eventer_agent.reminders import Reminders
from tests.integration.test_join import DANA, OWNER, Desk, _desk, _owner_and_dana

pytestmark = pytest.mark.anyio

# The party is on Dec 31: the day before, the day after, and 3 days after (the settle-up)
DAY_BEFORE, DAY_AFTER, SETTLE_DAY = date(2026, 12, 30), date(2027, 1, 1), date(2027, 1, 3)


class Outbox:
    def __init__(self, fail_for: int | None = None) -> None:
        self.sent: list[tuple[int, str]] = []
        self.fail_for = fail_for

    async def __call__(self, chat_id: int, text: str) -> None:
        if chat_id == self.fail_for:
            raise RuntimeError("blocked the bot")
        self.sent.append((chat_id, text))

    def to(self, chat_id: int) -> list[str]:
        return [text for to, text in self.sent if to == chat_id]


async def _party(desk: Desk, gateway: McpGateway) -> tuple[str, str]:
    """George's party with Dana (writes Hebrew): Wine ×2 (Dana brings it), Chips (open)."""
    token, event_id, _ = await _owner_and_dana(desk, gateway)
    async with gateway.connect(token) as mcp:
        wine = json.loads(
            (await mcp.call("add_item", {"event_id": event_id, "name": "Wine", "quantity": 2})).text
        )["item"]["id"]
        await mcp.call("add_item", {"event_id": event_id, "name": "Chips"})
    dana = await desk.accounts.account_for(DANA)
    assert dana is not None
    async with gateway.connect(dana.token) as mcp:
        await mcp.call("claim_item", {"item_id": wine, "quantity": 2})
    return token, event_id


def _reminders(agent_db: Engine, desk: Desk, gateway: McpGateway) -> Reminders:
    return Reminders(agent_db, desk.accounts, gateway)


async def test_the_day_before_everyone_hears_what_they_bring_in_their_language(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange
    desk = _desk(agent_db, admin, gateway)
    await _party(desk, gateway)
    outbox = Outbox()

    # Act
    result = await _reminders(agent_db, desk, gateway).run(DAY_BEFORE, outbox)

    # Assert - Dana in Hebrew with her wine; George: nothing picked yet, plus his digest
    dana = outbox.to(DANA)
    with check:
        assert dana == [
            "\n".join(
                [
                    HE.rem_tomorrow.format(title="New Year party"),
                    "",
                    HE.rem_bringing.format(items="Wine ×2"),
                    HE.rem_open.format(items="Chips", first="Chips"),
                ]
            )
        ]
    george = outbox.to(OWNER)
    with check:
        assert len(george) == 2 and george[0].endswith(
            "\n".join([EN.rem_nothing_yet, EN.rem_open.format(items="Chips", first="Chips")])
        )
    with check:
        assert george[1] == "\n".join(
            [
                EN.rem_digest_tomorrow.format(title="New Year party"),
                EN.rem_unclaimed.format(items="Chips"),
            ]
        )
    with check:
        assert (result.sent, result.already, result.failed) == (3, 0, 0)


async def test_a_second_run_the_same_day_sends_nothing(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange
    desk = _desk(agent_db, admin, gateway)
    await _party(desk, gateway)
    reminders, outbox = _reminders(agent_db, desk, gateway), Outbox()
    await reminders.run(DAY_BEFORE, outbox)

    # Act
    again = await reminders.run(DAY_BEFORE, outbox)

    # Assert
    assert (again.sent, again.already, len(outbox.sent)) == (0, 3, 3)


async def test_a_failed_send_is_tried_again_by_the_next_run(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange - Dana's message fails the first time
    desk = _desk(agent_db, admin, gateway)
    await _party(desk, gateway)
    reminders = _reminders(agent_db, desk, gateway)
    first = await reminders.run(DAY_BEFORE, Outbox(fail_for=DANA))

    # Act
    outbox = Outbox()
    second = await reminders.run(DAY_BEFORE, outbox)

    # Assert - only Dana's goes out the second time
    with check:
        assert (first.sent, first.failed) == (2, 1)
    with check:
        assert ([to for to, _ in outbox.sent], second.already) == ([DANA], 2)


async def test_three_days_after_each_person_hears_their_own_settle_up(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange - George paid 200 for both
    desk = _desk(agent_db, admin, gateway)
    token, event_id = await _party(desk, gateway)
    async with gateway.connect(token) as mcp:
        await mcp.call("add_expense", {"event_id": event_id, "amount": 200, "description": "Pizza"})
    outbox = Outbox()

    # Act
    await _reminders(agent_db, desk, gateway).run(SETTLE_DAY, outbox)

    # Assert - each sees only their own line
    with check:
        assert outbox.to(OWNER) == [
            "\n".join(
                [
                    EN.rem_after.format(title="New Year party"),
                    "• " + EN.rem_pays_you.format(name="Dana", amount="₪100"),
                    EN.rem_after_more,
                ]
            )
        ]
    with check:
        assert outbox.to(DANA) == [
            "\n".join(
                [
                    HE.rem_after.format(title="New Year party"),
                    "• " + HE.rem_you_pay.format(name="George", amount="₪100"),
                    HE.rem_after_more,
                ]
            )
        ]


async def test_no_settle_up_message_when_nothing_was_spent(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    desk = _desk(agent_db, admin, gateway)
    await _party(desk, gateway)
    outbox = Outbox()

    result = await _reminders(agent_db, desk, gateway).run(SETTLE_DAY, outbox)

    assert (result.sent, outbox.sent) == (0, [])


async def test_the_hosts_digest_names_open_items_and_quiet_guests(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange - 3 days before; Dana hasn't picked anything (no claims at all here)
    desk = _desk(agent_db, admin, gateway)
    token, event_id, _ = await _owner_and_dana(desk, gateway)
    async with gateway.connect(token) as mcp:
        await mcp.call("add_item", {"event_id": event_id, "name": "Cola"})
    outbox = Outbox()

    # Act
    await _reminders(agent_db, desk, gateway).run(date(2026, 12, 28), outbox)

    # Assert - only the host, no guest reminder yet
    assert outbox.sent == [
        (
            OWNER,
            "\n".join(
                [
                    EN.rem_digest_days.format(title="New Year party", days=3),
                    EN.rem_unclaimed.format(items="Cola"),
                    EN.rem_silent.format(names="Dana"),
                ]
            ),
        )
    ]


async def test_nothing_on_an_ordinary_day(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    desk = _desk(agent_db, admin, gateway)
    await _party(desk, gateway)

    found, unread = await _reminders(agent_db, desk, gateway).due(date(2026, 12, 12))

    assert (found, unread) == ([], 0)


async def test_one_unreadable_person_doesnt_stop_the_others(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange - George's eventer token no longer works
    desk = _desk(agent_db, admin, gateway)
    await _party(desk, gateway)
    reminders = _reminders(agent_db, desk, gateway)
    everyone = desk.accounts.everyone

    async def broken() -> Any:
        people = await everyone()
        from dataclasses import replace

        return [replace(p, token="etk_wrong") if p.telegram_user_id == OWNER else p for p in people]

    desk.accounts.everyone = broken  # type: ignore[method-assign]
    outbox = Outbox()

    # Act
    result = await reminders.run(DAY_BEFORE, outbox)

    # Assert - Dana still gets hers
    assert ([to for to, _ in outbox.sent], result.failed) == ([DANA], 1)


async def test_a_guest_sees_only_their_own_debts_never_anothers(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange - Max joins too; George paid 300 for the three of them
    from tests.integration.test_join import _sign_up

    desk = _desk(agent_db, admin, gateway)
    token, event_id = await _party(desk, gateway)
    async with gateway.connect(token) as mcp:
        code = json.loads((await mcp.call("create_invite", {"event_id": event_id})).text)["code"]
    await _sign_up(desk, MAX, "Max", code)
    async with gateway.connect(token) as mcp:
        await mcp.call("add_expense", {"event_id": event_id, "amount": 300, "description": "Food"})
    outbox = Outbox()

    # Act
    await _reminders(agent_db, desk, gateway).run(SETTLE_DAY, outbox)

    # Assert - Dana's message has her ₪100 to George and nothing about Max
    dana = outbox.to(DANA)
    with check:
        assert len(dana) == 1 and HE.rem_you_pay.format(name="George", amount="₪100") in dana[0]
    with check:
        assert "Max" not in dana[0]
    with check:  # George hears both
        assert all(name in outbox.to(OWNER)[0] for name in ("Dana", "Max"))


MAX = 4


async def test_the_day_after_everyone_is_asked_to_write_down_what_they_paid(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """George, 2026-12-23: the day after, a reminder to enter the expenses; the settle-up
    waits 3 days (people still add expenses the day after)."""
    # Arrange - an expense already there: still no settle-up the day after
    desk = _desk(agent_db, admin, gateway)
    token, event_id = await _party(desk, gateway)
    async with gateway.connect(token) as mcp:
        await mcp.call("add_expense", {"event_id": event_id, "amount": 200, "description": "Pizza"})
    outbox = Outbox()

    # Act
    await _reminders(agent_db, desk, gateway).run(DAY_AFTER, outbox)

    # Assert - each in their language; nobody's debts yet
    assert sorted(outbox.sent) == [
        (OWNER, EN.rem_add_expenses.format(title="New Year party", days=2)),
        (DANA, HE.rem_add_expenses.format(title="New Year party", days=2)),
    ]


async def test_the_expenses_reminder_goes_out_even_with_nothing_spent(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    desk = _desk(agent_db, admin, gateway)
    await _party(desk, gateway)
    outbox = Outbox()

    result = await _reminders(agent_db, desk, gateway).run(DAY_AFTER, outbox)

    assert result.sent == 2
