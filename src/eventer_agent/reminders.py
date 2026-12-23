"""B9 daily reminders (George, 2026-12-23), sent by the bot on its own once a day at 10:00:

- the day BEFORE an event, to every guest: where, what they're bringing, what's still open;
- the day AFTER, to every guest: write down what you paid, so the split is right;
- 3 days AFTER, to every guest: their own settle-up (skipped when nothing was spent) -
  George, 2026-12-23: not the day after, people still add expenses then;
- 1-3 days before, to the HOST: what nobody brings yet and who hasn't picked anything.

Each person's events are read with THEIR OWN token (they only ever see what eventer-mcp
shows them); the host's digest with the host's. Nothing goes to Claude. Every message is
noted in ReminderSent BEFORE it's sent, so a second run the same day sends nothing twice; a
send that fails removes its note, so the next run tries again. Logs: counts only."""

import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Literal

import anyio
from sqlalchemy import Engine, delete
from sqlmodel import Session, col

from eventer_agent.accounts import DbAccounts, Member
from eventer_agent.agent.errors import where
from eventer_agent.agent.texts import TEXTS, Texts
from eventer_agent.db import ReminderSent, run_in_session
from eventer_agent.gateway.mcp_client import McpGateway, McpSession

log = logging.getLogger(__name__)

Kind = Literal["tomorrow", "expenses", "settle", "digest"]
DIGEST_DAYS = (1, 2, 3)  # the host's digest: this many days before the event
EXPENSES_AFTER = 1  # "write down what you paid": days after the event
SETTLE_AFTER = 3  # each person's own settle-up: days after the event
MAX_ITEMS = 8  # longer lists end with "…"
PERSON_SECONDS = 30.0  # one person's reads; a stuck one never holds up the others


@dataclass(frozen=True)
class Reminder:
    kind: Kind
    event_id: str
    telegram_user_id: int
    text: str


@dataclass(frozen=True)
class RunResult:
    sent: int
    already: int  # sent earlier today (or being sent): skipped
    failed: int  # a read or a send that failed: tried again by the next run


Send = Callable[[int, str], Awaitable[None]]  # (telegram user id = their chat, text)


class Reminders:
    def __init__(self, engine: Engine, accounts: DbAccounts, gateway: McpGateway) -> None:
        self._engine = engine
        self._accounts = accounts
        self._gateway = gateway

    async def due(self, today: date) -> tuple[list[Reminder], int]:
        """Every reminder due today, and how many people couldn't be read."""
        found: list[Reminder] = []
        unread = 0
        for member in await self._accounts.everyone():
            try:
                with anyio.fail_after(PERSON_SECONDS):
                    found += await self._for(member, today)
            except Exception as error:
                unread += 1
                log.warning(
                    "reminders: a person not read: error=%s at %s",
                    type(error).__name__,
                    where(error),
                )
        return found, unread

    async def run(self, today: date, send: Send) -> RunResult:
        reminders, unread = await self.due(today)
        sent = already = 0
        failed = unread
        for reminder in reminders:
            if not await self._claim(reminder, today):
                already += 1
                continue
            try:
                await send(reminder.telegram_user_id, reminder.text)
                sent += 1
            except Exception as error:
                failed += 1
                log.warning(
                    "reminder not sent: kind=%s error=%s", reminder.kind, type(error).__name__
                )
                await self._unclaim(reminder, today)
        log.info("reminders: sent=%s already=%s failed=%s", sent, already, failed)
        return RunResult(sent, already, failed)

    # --- what one person gets ---------------------------------------------------------------

    async def _for(self, member: Member, today: date) -> list[Reminder]:
        texts = TEXTS[member.lang]
        found: list[Reminder] = []
        async with self._gateway.connect(member.token) as mcp:
            events = (await _json(mcp, "list_my_events", {})).get("events") or []
            for event in events:
                day = date.fromisoformat(event["date"])
                event_id = event["id"]
                text: str | None = None
                if day == today + timedelta(days=1):
                    text = await _tomorrow(mcp, event, member, texts)
                    found.append(Reminder("tomorrow", event_id, member.telegram_user_id, text))
                if day == today - timedelta(days=EXPENSES_AFTER):
                    text = texts.rem_add_expenses.format(
                        title=_plain(event["title"]), days=SETTLE_AFTER - EXPENSES_AFTER
                    )
                    found.append(Reminder("expenses", event_id, member.telegram_user_id, text))
                if day == today - timedelta(days=SETTLE_AFTER):
                    text = await _after(mcp, event, member, texts)
                    if text is not None:
                        found.append(Reminder("settle", event_id, member.telegram_user_id, text))
                days_left = (day - today).days
                if event.get("my_role") == "host" and days_left in DIGEST_DAYS:
                    text = await _digest(mcp, event, member, texts, days_left)
                    found.append(Reminder("digest", event_id, member.telegram_user_id, text))
        return found

    # --- sent once ------------------------------------------------------------------------

    async def _claim(self, reminder: Reminder, today: date) -> bool:
        """Note it as sent; False if it already was (the primary key decides, also across
        two runs at once)."""

        def work(session: Session) -> bool:
            key = (reminder.kind, reminder.event_id, reminder.telegram_user_id, today)
            if session.get(ReminderSent, key) is not None:
                return False
            session.add(
                ReminderSent(
                    kind=reminder.kind,
                    event_id=reminder.event_id,
                    telegram_user_id=reminder.telegram_user_id,
                    day=today,
                )
            )
            session.commit()
            return True

        try:
            return await run_in_session(self._engine, work)
        except Exception as error:  # two runs at once: the other one noted it first
            log.warning("reminder not claimed: error=%s", type(error).__name__)
            return False

    async def _unclaim(self, reminder: Reminder, today: date) -> None:
        def work(session: Session) -> None:
            session.exec(
                delete(ReminderSent).where(
                    col(ReminderSent.kind) == reminder.kind,
                    col(ReminderSent.event_id) == reminder.event_id,
                    col(ReminderSent.telegram_user_id) == reminder.telegram_user_id,
                    col(ReminderSent.day) == today,
                )
            )
            session.commit()

        await run_in_session(self._engine, work)


# --- the messages ---------------------------------------------------------------------------


async def _tomorrow(mcp: McpSession, event: dict[str, Any], member: Member, texts: Texts) -> str:
    details = (await _json(mcp, "get_event", {"event_id": event["id"]}))["event"]
    listed = await _json(mcp, "shopping_list", {"event_id": event["id"]})
    mine = _lines_of(listed, lambda g: g.get("user_id") == member.eventer_user_id)
    open_items = _lines_of(listed, lambda g: g.get("kind") == "unclaimed")
    lines = [texts.rem_tomorrow.format(title=_plain(details["title"]))]
    if details.get("location"):
        lines.append(texts.rem_where.format(place=_plain(details["location"])))
    if details.get("notes"):
        lines.append(texts.rem_notes.format(notes=_plain(details["notes"])))
    lines.append("")
    lines.append(texts.rem_bringing.format(items=_list(mine)) if mine else texts.rem_nothing_yet)
    if open_items:
        first = _plain(open_items[0]["name"])
        lines.append(texts.rem_open.format(items=_list(open_items), first=first))
    else:
        lines.append(texts.rem_all_taken)
    return "\n".join(lines)


async def _after(
    mcp: McpSession, event: dict[str, Any], member: Member, texts: Texts
) -> str | None:
    """The person's own settle-up, or None when nothing was spent (no message)."""
    spent = await _json(mcp, "list_expenses", {"event_id": event["id"]})
    if not spent.get("expenses"):
        return None
    settle = await _json(mcp, "settle_up", {"event_id": event["id"]})
    me = member.eventer_user_id
    lines = [texts.rem_after.format(title=_plain(event["title"]))]
    mine = [
        texts.rem_you_pay.format(name=_plain(t["payee"]), amount=_amount(t["amount"]))
        if t["payer_id"] == me
        else texts.rem_pays_you.format(name=_plain(t["payer"]), amount=_amount(t["amount"]))
        for t in settle.get("transfers") or []
        if me in (t["payer_id"], t["payee_id"])
    ]
    lines += [f"• {line}" for line in mine] or [texts.rem_even]
    lines.append(texts.rem_after_more)
    return "\n".join(lines)


async def _digest(
    mcp: McpSession, event: dict[str, Any], member: Member, texts: Texts, days_left: int
) -> str:
    listed = await _json(mcp, "shopping_list", {"event_id": event["id"]})
    guests = (await _json(mcp, "list_guests", {"event_id": event["id"]})).get("guests") or []
    bringers = {g.get("user_id") for g in listed.get("groups") or [] if g.get("kind") == "person"}
    silent = [
        _plain(g["display_name"])
        for g in guests
        if g["user_id"] not in bringers and g["user_id"] != member.eventer_user_id
    ]
    open_items = _lines_of(listed, lambda g: g.get("kind") == "unclaimed")
    title = _plain(event["title"])
    lines = [
        texts.rem_digest_tomorrow.format(title=title)
        if days_left == 1
        else texts.rem_digest_days.format(title=title, days=days_left)
    ]
    if open_items:
        lines.append(texts.rem_unclaimed.format(items=_list(open_items)))
    if silent:
        lines.append(texts.rem_silent.format(names=", ".join(silent[:MAX_ITEMS])))
    if not open_items and not silent:
        lines.append(texts.rem_all_set)
    return "\n".join(lines)


# --- helpers ----------------------------------------------------------------------------


async def _json(mcp: McpSession, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    outcome = await mcp.call(tool, arguments)
    if outcome.is_error:
        raise RuntimeError(f"{tool} refused")
    return json.loads(outcome.text)


def _lines_of(
    listed: dict[str, Any], group: Callable[[dict[str, Any]], bool]
) -> list[dict[str, Any]]:
    return [line for g in listed.get("groups") or [] if group(g) for line in g.get("lines") or []]


def _name(line: dict[str, Any]) -> str:
    quantity = line.get("quantity") or 1
    name = _plain(line["name"])
    return f"{name} ×{quantity}" if quantity > 1 else name


def _list(lines: list[dict[str, Any]]) -> str:
    names = [_name(line) for line in lines[:MAX_ITEMS]]
    return ", ".join(names) + (", …" if len(lines) > MAX_ITEMS else "")


def _amount(formatted: str) -> str:
    return formatted.removesuffix(".00")


def _plain(value: str) -> str:
    value = " ".join(str(value).split())
    return value[:60] + "…" if len(value) > 60 else value
