"""B9 daily reminders through the real eventer-mcp and the bot's database: who gets what on
which day, in their language, read with their own token, and never twice."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, timedelta
from typing import Any

import pytest
from pytest_check import check
from sqlalchemy import Engine
from sqlmodel import Session, select
from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TimedOut

from eventer_agent.agent.texts import EN, HE
from eventer_agent.db import ReminderSent
from eventer_agent.gateway.admin import AdminClient
from eventer_agent.gateway.mcp_client import McpGateway, McpSession, ToolOutcome
from eventer_agent.reminders import NOTED, Reminders, _marked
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

    # Assert - Dana in Hebrew with her wine; George one message (the day-1 digest is in it)
    with check:
        assert outbox.to(DANA) == [
            _marked(
                "\n".join(
                    [
                        HE.rem_tomorrow.format(title="New Year party"),
                        "",
                        HE.rem_bringing.format(items="Wine ×2"),
                        HE.rem_open.format(items="Chips", first="Chips"),
                    ]
                ),
                "he",
            )
        ]
    george = outbox.to(OWNER)
    with check:
        assert len(george) == 1 and george[0].endswith(
            _marked(
                "\n".join([EN.rem_nothing_yet, EN.rem_open.format(items="Chips", first="Chips")]),
                "en",
            )
        )
    with check:
        assert (result.sent, result.already, result.failed) == (2, 0, 0)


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
    assert (again.sent, again.already, len(outbox.sent)) == (0, 2, 2)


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
        assert (first.sent, first.failed) == (1, 1)
    with check:
        assert ([to for to, _ in outbox.sent], second.already) == ([DANA], 1)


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
            _marked(
                "\n".join(
                    [
                        EN.rem_after.format(title="New Year party"),
                        "• " + EN.rem_pays_you.format(name="Dana", amount="₪100"),
                        EN.rem_after_more,
                    ]
                ),
                "en",
            )
        ]
    with check:
        assert outbox.to(DANA) == [
            _marked(
                "\n".join(
                    [
                        HE.rem_after.format(title="New Year party"),
                        "• " + HE.rem_you_pay.format(name="George", amount="₪100"),
                        HE.rem_after_more,
                    ]
                ),
                "he",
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
            _marked(
                "\n".join(
                    [
                        EN.rem_digest_days.format(title="New Year party", days=3),
                        EN.rem_unclaimed.format(items="Cola"),
                        EN.rem_silent.format(names="Dana"),
                    ]
                ),
                "en",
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
        (OWNER, _marked(EN.rem_add_expenses.format(title="New Year party"), "en")),
        (DANA, _marked(HE.rem_add_expenses.format(title="New Year party"), "he")),
    ]


async def test_the_expenses_reminder_goes_out_even_with_nothing_spent(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    desk = _desk(agent_db, admin, gateway)
    await _party(desk, gateway)
    outbox = Outbox()

    result = await _reminders(agent_db, desk, gateway).run(DAY_AFTER, outbox)

    assert result.sent == 2


# --- review fixes ------------------------------------------------------------------------


class Telegram:
    """A send that raises what Telegram would."""

    def __init__(self, error: Exception, times: int = 1) -> None:
        self.error, self.times = error, times
        self.sent: list[tuple[int, str]] = []

    async def __call__(self, chat_id: int, text: str) -> None:
        if self.times > 0:
            self.times -= 1
            raise self.error
        self.sent.append((chat_id, text))


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (TimedOut(), "maybe"),
        (NetworkError("reset"), "maybe"),
        (Forbidden("blocked"), "blocked"),
        (BadRequest("Chat not found"), "blocked"),
    ],
    ids=["timed out", "network", "blocked", "chat gone"],
)
async def test_a_send_that_may_have_arrived_or_never_will_isnt_sent_again(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway, error: Exception, kind: str
) -> None:
    """Review: a timeout MAY have delivered it - sending again breaks "never twice"; a
    block won't change. Both keep their note; the 10:05 run sends nothing more."""
    # Arrange - only George, one message; the first send raises
    desk = _desk(agent_db, admin, gateway)
    await _owner_with_event_tomorrow(desk, gateway)
    reminders = _reminders(agent_db, desk, gateway)
    telegram = Telegram(error)

    # Act
    first = await reminders.run(DAY_BEFORE, telegram)
    second = await reminders.run(DAY_BEFORE, telegram)

    # Assert
    with check:
        assert getattr(first, kind) == 1
    with check:
        assert (second.already, telegram.sent) == (1, [])


# PTB 22.2 itself warns while building the error's text (its int `retry_after`); the code
# under test reads it without a warning
@pytest.mark.filterwarnings("ignore::telegram.warnings.PTBDeprecationWarning")
async def test_retry_after_is_waited_once_and_sent(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    desk = _desk(agent_db, admin, gateway)
    await _owner_with_event_tomorrow(desk, gateway)
    telegram = Telegram(RetryAfter(timedelta(0)))

    result = await _reminders(agent_db, desk, gateway).run(DAY_BEFORE, telegram)

    assert (result.sent, len(telegram.sent)) == (1, 1)


async def test_a_sent_reminder_goes_into_the_persons_history(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """Review: 'Write e.g. "I'll bring Chips"' - Claude must know which event it answers."""
    # Arrange
    desk = _desk(agent_db, admin, gateway)
    await _party(desk, gateway)
    reminders = Reminders(agent_db, desk.accounts, gateway, desk.history)

    # Act
    await reminders.run(DAY_BEFORE, Outbox())

    # Assert - Dana's history ends with the bot's reminder, as a notice is noted
    history = await desk.history.messages(DANA)
    with check:
        assert NOTED in json.dumps(history[-2]["content"], ensure_ascii=False)
    with check:
        assert "New Year party" in json.dumps(history[-1]["content"], ensure_ascii=False)


async def test_one_refused_event_doesnt_cost_the_others(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """Review: a refused call for one event dropped all of a person's reminders."""
    # Arrange - two events tomorrow; the second one's shopping list is refused
    desk = _desk(agent_db, admin, gateway, join_gateway=None)
    token, _ = await _owner_with_event_tomorrow(desk, gateway)
    async with gateway.connect(token) as mcp:
        await mcp.call("create_event", {"title": "BBQ", "date": "2026-12-31"})
    refusing = RefusesListOf("BBQ", gateway)
    outbox = Outbox()

    # Act
    result = await Reminders(agent_db, desk.accounts, refusing).run(DAY_BEFORE, outbox)

    # Assert - New Year party's message went; BBQ counted as failed
    with check:
        assert len(outbox.to(OWNER)) == 1 and "New Year party" in outbox.to(OWNER)[0]
    with check:
        assert result.failed == 1


def test_a_hebrew_line_starting_with_a_latin_name_reads_right_to_left() -> None:
    """Review: "Dana משלם/ת לכם ₪50" began with a Latin name and showed left to right."""
    text = _marked(HE.rem_pays_you.format(name="Dana", amount="₪50"), "he")

    assert text.startswith("\u200f") and text.endswith("₪50")


async def test_forget_deletes_their_reminder_notes(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange
    desk = _desk(agent_db, admin, gateway)
    await _party(desk, gateway)
    await _reminders(agent_db, desk, gateway).run(DAY_BEFORE, Outbox())

    # Act
    await desk.accounts.forget(DANA)

    # Assert
    with Session(agent_db) as session:
        rows = session.exec(select(ReminderSent)).all()
    assert {row.telegram_user_id for row in rows} == {OWNER}


async def test_the_hosts_tomorrow_names_who_hasnt_picked_anything(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange - Dana joined but picked nothing
    desk = _desk(agent_db, admin, gateway)
    token, event_id, _ = await _owner_and_dana(desk, gateway)
    outbox = Outbox()

    # Act
    await _reminders(agent_db, desk, gateway).run(DAY_BEFORE, outbox)

    # Assert - one message for George, with Dana in it; Dana's own has no such line
    george = outbox.to(OWNER)
    with check:
        assert len(george) == 1 and EN.rem_silent.format(names="Dana") in george[0]
    with check:
        assert "Dana" not in outbox.to(DANA)[0]


async def _owner_with_event_tomorrow(desk: Desk, gateway: McpGateway) -> tuple[str, str]:
    from tests.integration.test_join import _owner_with_event

    return await _owner_with_event(desk, gateway)


class RefusesListOf(McpGateway):
    def __init__(self, title: str, real: McpGateway) -> None:
        self.title, self._real = title, real

    @asynccontextmanager
    async def connect(self, token: str) -> AsyncIterator[Any]:
        async with self._real.connect(token) as session:
            yield _RefusesList(self, session)


class _RefusesList:
    def __init__(self, owner: RefusesListOf, session: McpSession) -> None:
        self._owner, self._session = owner, session
        self._ids: set[str] = set()

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        outcome = await self._session.call(name, arguments)
        if name == "list_my_events":
            events = json.loads(outcome.text)["events"]
            self._ids = {e["id"] for e in events if e["title"] == self._owner.title}
        if name == "shopping_list" and arguments.get("event_id") in self._ids:
            return ToolOutcome("refused", True)
        return outcome


async def test_a_refused_message_is_retried_by_the_next_run(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """Review: BadRequest is a NetworkError in python-telegram-bot - "message is too long"
    counted as "maybe sent" and was never retried."""
    # Arrange
    desk = _desk(agent_db, admin, gateway)
    await _owner_with_event_tomorrow(desk, gateway)
    reminders = _reminders(agent_db, desk, gateway)
    telegram = Telegram(BadRequest("Message is too long"))

    # Act
    first = await reminders.run(DAY_BEFORE, telegram)
    second = await reminders.run(DAY_BEFORE, telegram)

    # Assert
    assert (first.failed, first.maybe, second.sent, len(telegram.sent)) == (1, 0, 1, 1)


async def test_a_maybe_sent_reminder_is_noted_in_the_history(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    desk = _desk(agent_db, admin, gateway)
    await _owner_with_event_tomorrow(desk, gateway)
    reminders = Reminders(agent_db, desk.accounts, gateway, desk.history)

    await reminders.run(DAY_BEFORE, Telegram(TimedOut()))

    history = await desk.history.messages(OWNER)
    assert NOTED in json.dumps(history[-2]["content"], ensure_ascii=False)


async def test_a_missed_settle_up_catches_up_once_on_a_later_day(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """Review: on the free plan the bot may sleep through Jan 3 - the settle-up must arrive
    at the next run (delayed, never lost), and still only once."""
    # Arrange - George paid 200; no run on Jan 3 at all
    desk = _desk(agent_db, admin, gateway)
    token, event_id = await _party(desk, gateway)
    async with gateway.connect(token) as mcp:
        await mcp.call("add_expense", {"event_id": event_id, "amount": 200, "description": "Pizza"})
    reminders, outbox = _reminders(agent_db, desk, gateway), Outbox()

    # Act - the first run is on Jan 4, then Jan 5
    jan4 = await reminders.run(date(2027, 1, 4), outbox)
    jan5 = await reminders.run(date(2027, 1, 5), outbox)

    # Assert - each person once, on Jan 4; nothing on Jan 5
    with check:
        assert (jan4.sent, sorted(to for to, _ in outbox.sent)) == (2, sorted([OWNER, DANA]))
    with check:
        assert (jan5.sent, jan5.already) == (0, 2)


async def test_a_late_expenses_reminder_goes_only_before_the_settle_up(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    # Arrange - asleep on Jan 1: the first run is on Jan 2 (still before the settle-up)
    desk = _desk(agent_db, admin, gateway)
    await _party(desk, gateway)
    reminders, outbox = _reminders(agent_db, desk, gateway), Outbox()

    # Act
    await reminders.run(date(2027, 1, 2), outbox)
    on_settle_day = await reminders.run(SETTLE_DAY, Outbox())

    # Assert - the expenses reminder went on Jan 2; on Jan 3 not again (nothing spent: no settle)
    with check:
        assert len(outbox.sent) == 2 and all("Thanks" in t or "תודה" in t for _, t in outbox.sent)
    with check:
        assert on_settle_day.sent == 0


async def test_no_catch_up_after_a_week(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    desk = _desk(agent_db, admin, gateway)
    token, event_id = await _party(desk, gateway)
    async with gateway.connect(token) as mcp:
        await mcp.call("add_expense", {"event_id": event_id, "amount": 200, "description": "Pizza"})

    found, _ = await _reminders(agent_db, desk, gateway).due(date(2027, 1, 12))

    assert found == []


async def test_events_before_the_reminders_first_day_get_nothing(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """Review: the catch-up reaches a week back - on the deploy day the soft-launch and
    test events (Dec 19-23) would have got settle-ups."""
    # Arrange - a test event on Dec 20 with an expense; the reminders start on Dec 24
    desk = _desk(agent_db, admin, gateway)
    token, _ = await _party(desk, gateway)
    async with gateway.connect(token) as mcp:
        old = json.loads(
            (await mcp.call("create_event", {"title": "Soft launch", "date": "2026-12-20"})).text
        )["event"]["id"]
        await mcp.call("add_expense", {"event_id": old, "amount": 90, "description": "Snacks"})
    reminders = Reminders(agent_db, desk.accounts, gateway, not_before=date(2026, 12, 24))

    # Act - Dec 24: the Dec 20 event would be due for a catch-up settle-up
    found, _ = await reminders.due(date(2026, 12, 24))

    # Assert
    assert [r for r in found if r.kind == "settle"] == []


async def test_an_event_from_the_first_day_on_still_counts(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    desk = _desk(agent_db, admin, gateway)
    await _party(desk, gateway)  # Dec 31
    reminders = Reminders(agent_db, desk.accounts, gateway, not_before=date(2026, 12, 31))

    found, _ = await reminders.due(DAY_BEFORE)

    assert {r.kind for r in found} == {"tomorrow"}
