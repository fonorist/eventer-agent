"""B9 daily reminders (George, 2026-12-23), sent by the bot on its own once a day at 10:00:

- the day BEFORE an event, to every guest: where, what they're bringing, what's still open
  (for the host also who hasn't picked anything - the day-1 digest, in the same message);
- the day AFTER, to every guest: write down what you paid, so the split is right;
- 3 days AFTER, to every guest: their own settle-up (skipped when nothing was spent) -
  George, 2026-12-23: not the day after, people still add expenses then. A one-time message
  (expenses, settle) a sleeping bot missed goes out at its next run, up to a week late;
- 2-3 days before, to the HOST: what nobody brings yet and who hasn't picked anything.

Days are counted from each event's own date. Each person's events are read with THEIR OWN
token (they only ever see what eventer-mcp shows them); the host's digest with the host's.
Nothing goes to Claude. Every message is noted in ReminderSent BEFORE it's sent, so a second
run the same day sends nothing twice - the bot's own clock runs at 10:00 and 10:05, and the second
catches what the first missed (a cold start, a refused read). A send Telegram surely refused
removes its note (the second run tries again); one that MAY have arrived (a timeout) keeps
it - "maybe sent" beats "sent twice"; a blocked bot keeps it too (that won't change). A sent
message goes into the person's history like a notice, so Claude knows which event "I'll
bring Chips" answers. Logs: counts only."""

import json
import logging
import warnings
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, Literal, Protocol

import anyio
from sqlalchemy import Engine, delete
from sqlmodel import Session, col
from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TimedOut
from telegram.warnings import PTBDeprecationWarning

from eventer_agent.accounts import DbAccounts, Member
from eventer_agent.agent.errors import where
from eventer_agent.agent.history import History, NewTurn
from eventer_agent.agent.prompts import user_turn
from eventer_agent.agent.texts import TEXTS, Lang, Texts
from eventer_agent.db import ReminderSent, run_in_session
from eventer_agent.gateway.mcp_client import McpGateway, McpSession
from eventer_agent.hosting.money import MARK

log = logging.getLogger(__name__)

Kind = Literal["tomorrow", "expenses", "settle", "digest", "notes"]  # notes: announce.py
DIGEST_DAYS = (2, 3)  # the host's digest: this many days before (day 1: in "tomorrow")
EXPENSES_AFTER = 1  # "write down what you paid": days after the event
SETTLE_AFTER = 3  # each person's own settle-up: days after the event
# A one-time message (expenses, settle) a sleeping bot missed goes out at its next run, up
# to this many days late - it's delayed, never lost (review: the free plan sleeps)
CATCH_UP_DAYS = 7
# Events dated before the reminders' first day get none: the catch-up reaches a week back,
# and the soft-launch / test events of Dec 19-23 must not get settle-ups (review)
NOT_BEFORE = date(2026, 12, 24)
MAX_ITEMS = 8  # longer lists end with "…"
PERSON_SECONDS = 30.0  # one person's reads; a stuck one never holds up the others
MAX_RETRY_AFTER = 30.0  # Telegram's "retry after N s": waited once, up to this
NOTED = "(no message from you: the bot told you this on its own)"  # as for notices


@dataclass(frozen=True)
class Reminder:
    kind: Kind
    event_id: str
    telegram_user_id: int
    text: str
    name: str = ""  # their display name (for the history turn)
    # Noted under this day: the event's day for the one-time kinds (expenses, settle) - so a
    # late catch-up still sends them once; None = the run's day (tomorrow, the daily digest)
    once_for: date | None = None


@dataclass(frozen=True)
class RunResult:
    sent: int
    already: int  # sent earlier today (or being sent): skipped
    failed: int  # a read, a note or a send that surely failed: the second run tries again
    maybe: int = 0  # no answer from Telegram: it MAY have arrived - not sent again
    blocked: int = 0  # they blocked the bot: kept as noted (it won't change)


Send = Callable[[int, str], Awaitable[None]]  # (telegram user id = their chat, text)
Claim = Literal["claimed", "already", "failed"]
Delivery = Literal["sent", "failed", "maybe", "blocked"]


class Reminders:
    def __init__(
        self,
        engine: Engine,
        accounts: DbAccounts,
        gateway: McpGateway,
        history: History | None = None,
        *,
        not_before: date = NOT_BEFORE,
    ) -> None:
        self._engine = engine
        self._not_before = not_before
        self._accounts = accounts
        self._gateway = gateway
        self._history = history  # None: nothing goes into the histories

    async def due(self, today: date) -> tuple[list[Reminder], int]:
        """Every reminder due today, and how many people or events couldn't be read."""
        found: list[Reminder] = []
        unread = 0
        for member in await self._accounts.everyone():
            try:
                with anyio.fail_after(PERSON_SECONDS):
                    reminders, failed_events = await self._for(member, today)
                found += reminders
                unread += failed_events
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
        counts = {"sent": 0, "already": 0, "failed": unread, "maybe": 0, "blocked": 0}
        for reminder in reminders:
            claim = await self._claim(reminder, today)
            if claim != "claimed":
                counts[claim] += 1
                continue
            delivery = await deliver(send, reminder)
            counts[delivery] += 1
            if delivery == "failed":  # surely not delivered: the second run tries again
                await self._unclaim(reminder, today)
            elif delivery in ("sent", "maybe"):
                # "maybe" is noted too: it most likely arrived, and a reply to it must reach
                # Claude with its context (the more helpful mistake - review)
                await self._note(reminder, today)
        log.info(
            "reminders: sent=%s already=%s failed=%s maybe=%s blocked=%s",
            counts["sent"],
            counts["already"],
            counts["failed"],
            counts["maybe"],
            counts["blocked"],
        )
        return RunResult(**counts)

    # --- what one person gets ---------------------------------------------------------------

    async def _for(self, member: Member, today: date) -> tuple[list[Reminder], int]:
        """This person's reminders, and how many of their events couldn't be read - one
        refused event never costs the others (review)."""
        found: list[Reminder] = []
        failed = 0
        async with self._gateway.connect(member.token) as mcp:
            events = (await _json(mcp, "list_my_events", {})).get("events") or []
            for event in events:
                if date.fromisoformat(event["date"]) < self._not_before:
                    continue  # before the reminders existed (test events): never
                try:
                    found += await _for_event(mcp, member, event, today)
                except Exception as error:
                    failed += 1
                    log.warning(
                        "reminders: an event not read: error=%s at %s",
                        type(error).__name__,
                        where(error),
                    )
        return found, failed

    # --- sent once, noted -------------------------------------------------------------------

    async def _claim(self, reminder: Reminder, today: date) -> Claim:
        """Note it as sent: "already" if it was (the primary key decides, also across two
        runs at once), "failed" if the database couldn't (not sent; the second run tries)."""

        def work(session: Session) -> Claim:
            day = reminder.once_for or today
            key = (reminder.kind, reminder.event_id, reminder.telegram_user_id, day)
            if session.get(ReminderSent, key) is not None:
                return "already"
            session.add(
                ReminderSent(
                    kind=reminder.kind,
                    event_id=reminder.event_id,
                    telegram_user_id=reminder.telegram_user_id,
                    day=day,
                )
            )
            session.commit()
            return "claimed"

        try:
            return await run_in_session(self._engine, work)
        except Exception as error:  # the database, or two runs inserting the same row at once
            log.warning("reminder not claimed: error=%s", type(error).__name__)
            return "failed"

    async def _unclaim(self, reminder: Reminder, today: date) -> None:
        def work(session: Session) -> None:
            session.exec(
                delete(ReminderSent).where(
                    col(ReminderSent.kind) == reminder.kind,
                    col(ReminderSent.event_id) == reminder.event_id,
                    col(ReminderSent.telegram_user_id) == reminder.telegram_user_id,
                    col(ReminderSent.day) == (reminder.once_for or today),
                )
            )
            session.commit()

        try:
            await run_in_session(self._engine, work)
        except Exception as error:  # it stays noted: this one message is lost, not the run
            log.warning("reminder not unclaimed: error=%s", type(error).__name__)

    async def _note(self, reminder: Reminder, today: date) -> None:
        """Into the person's history like a notice (insert-only, no chat lock - CLAUDE.md):
        Claude then knows which event "I'll bring Chips" answers. Best effort."""
        if self._history is None:
            return
        turn = user_turn(name=reminder.name, today=today, chat="private", text=NOTED)
        new = NewTurn(reminder.telegram_user_id, reminder.telegram_user_id, turn, reminder.text)
        try:
            await self._history.add_many([new])
        except Exception as error:
            log.warning("reminder not noted: error=%s", type(error).__name__)


async def deliver(send: Send, reminder: Reminder) -> Delivery:
    """One send, by what Telegram said: a timeout MAY have delivered it; a block won't
    change; "retry after" is waited once; anything else surely didn't arrive."""
    for attempt in (1, 2):
        try:
            await send(reminder.telegram_user_id, reminder.text)
            return "sent"
        except RetryAfter as error:
            with warnings.catch_warnings():  # PTB 22.2 warns on reading it as an int; both work
                warnings.simplefilter("ignore", PTBDeprecationWarning)
                wait = error.retry_after
            seconds = wait.total_seconds() if isinstance(wait, timedelta) else float(wait)
            if attempt == 2 or seconds > MAX_RETRY_AFTER:
                return "failed"
            await anyio.sleep(seconds)
        except Forbidden:
            log.info("reminder: the person blocked the bot: kind=%s", reminder.kind)
            return "blocked"
        except BadRequest as error:  # a NetworkError subclass, but Telegram surely refused it
            if "chat not found" in str(error).lower():  # won't change: like a block
                log.info("reminder: the chat is gone: kind=%s", reminder.kind)
                return "blocked"
            log.warning("reminder refused: kind=%s error=%s", reminder.kind, type(error).__name__)
            return "failed"
        except (TimedOut, NetworkError) as error:  # no answer: it MAY have arrived
            log.warning(
                "reminder maybe sent: kind=%s error=%s", reminder.kind, type(error).__name__
            )
            return "maybe"
        except Exception as error:
            log.warning("reminder not sent: kind=%s error=%s", reminder.kind, type(error).__name__)
            return "failed"
    return "failed"  # pragma: no cover - the loop always returns


# --- the messages ---------------------------------------------------------------------------


async def _for_event(
    mcp: McpSession, member: Member, event: dict[str, Any], today: date
) -> list[Reminder]:
    texts = TEXTS[member.lang]
    day = date.fromisoformat(event["date"])
    days_left = (day - today).days
    found: list[Reminder] = []

    def reminder(kind: Kind, text: str, once_for: date | None = None) -> None:
        text = marked(text, member.lang)
        found.append(
            Reminder(
                kind, event["id"], member.telegram_user_id, text, member.display_name, once_for
            )
        )

    days_after = -days_left
    if days_left == 1:  # only the day before: "tomorrow" on the day itself would be wrong
        reminder("tomorrow", await _tomorrow(mcp, event, member, texts))
    # The day after - or later, if the bot slept - but only before the settle-up is due
    # (then the settle-up says it all)
    if EXPENSES_AFTER <= days_after < SETTLE_AFTER:
        text = texts.rem_add_expenses.format(title=_plain(event["title"]))
        reminder("expenses", text, once_for=day)
    if SETTLE_AFTER <= days_after <= SETTLE_AFTER + CATCH_UP_DAYS:
        settle = await _after(mcp, event, member, texts)
        if settle is not None:
            reminder("settle", settle, once_for=day)
    if event.get("my_role") == "host" and days_left in DIGEST_DAYS:
        reminder("digest", await _digest(mcp, event, member, texts, days_left))
    return found


async def _tomorrow(mcp: McpSession, event: dict[str, Any], member: Member, texts: Texts) -> str:
    """For the host, also who hasn't picked anything yet (the day-1 digest, in one message)."""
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
    if event.get("my_role") == "host":
        silent = await _silent(mcp, event, listed, member)
        if silent:
            lines.append(texts.rem_silent.format(names=", ".join(silent[:MAX_ITEMS])))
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
    silent = await _silent(mcp, event, listed, member)
    open_items = _lines_of(listed, lambda g: g.get("kind") == "unclaimed")
    title = _plain(event["title"])
    lines = [texts.rem_digest_days.format(title=title, days=days_left)]
    if open_items:
        lines.append(texts.rem_unclaimed.format(items=_list(open_items)))
    if silent:
        lines.append(texts.rem_silent.format(names=", ".join(silent[:MAX_ITEMS])))
    if not open_items and not silent:
        lines.append(texts.rem_all_set)
    return "\n".join(lines)


# --- helpers ----------------------------------------------------------------------------


async def _silent(
    mcp: McpSession, event: dict[str, Any], listed: dict[str, Any], member: Member
) -> list[str]:
    """Guests (not the host) who haven't picked anything to bring."""
    guests = (await _json(mcp, "list_guests", {"event_id": event["id"]})).get("guests") or []
    bringers = {g.get("user_id") for g in listed.get("groups") or [] if g.get("kind") == "person"}
    return [
        _plain(g["display_name"])
        for g in guests
        if g["user_id"] not in bringers and g["user_id"] != member.eventer_user_id
    ]


async def _json(mcp: McpSession, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    outcome = await mcp.call(tool, arguments)
    if outcome.is_error:
        raise RuntimeError(f"{tool} refused")
    return json.loads(outcome.text)


def _lines_of(
    listed: dict[str, Any], group: Callable[[dict[str, Any]], bool]
) -> list[dict[str, Any]]:
    return [line for g in listed.get("groups") or [] if group(g) for line in g.get("lines") or []]


def marked(text: str, lang: Lang) -> str:
    """Every line starts with its language's direction mark: a Hebrew line that begins with
    a Latin name ("Dana", "BBQ") would otherwise read left to right (review; money.py)."""
    mark = MARK[lang]
    return "\n".join(mark + line if line else line for line in text.split("\n"))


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


# --- the bot's own clock (George, 2026-12-23: no outside cron needed) -------------------

START = time(10, 0)  # Israel time: the day's first run, or the first moment after it
END = time(21, 0)  # never later (a late wake-up at 23:40 waits for tomorrow - review)
RETRY_AFTER = timedelta(minutes=5)  # the day's second run (the retry)
CHECK_EVERY = 60.0  # seconds between looks at the clock


class Job(Protocol):
    """Another daily job on the same clock (announce.Announcer: the patch notes)."""

    async def run(self, send: Send) -> RunResult: ...


async def run_daily(
    reminders: Reminders,
    send: Send,
    *,
    now: Callable[[], datetime],
    sleep: Callable[[float], Awaitable[None]] = anyio.sleep,
    also: Job | None = None,
    also_send: Send | None = None,
) -> None:
    """Forever, while the bot runs: from 10:00 (Israel) the day's reminders, and once more
    5 minutes later - never after 21:00. A bot that was asleep or down at 10:00 runs them as
    soon as it's up again, so no outside service's ANSWER decides whether they go out
    (cron-job.org disables failing jobs - George). But on Render's free plan something still
    has to WAKE the bot (PLAN: the keep-alive, then a daily wake-up or the paid plan); a
    missed one-time message catches up at the next run (CATCH_UP_DAYS). The day's runs are
    remembered in memory only: every restart or wake-up after 10:05 runs once at once, on
    purpose - harmless, nothing is sent twice (ReminderSent). A failed run never stops it."""
    runs: dict[date, list[datetime]] = {}
    while True:
        moment = now()
        today = moment.date()
        done = runs.get(today, [])
        due = START <= moment.time() < END and (
            not done or (len(done) == 1 and moment - done[0] >= RETRY_AFTER)
        )
        if due:
            if also is not None:  # the patch notes first: they explain what follows
                try:
                    await also.run(also_send or send)
                except Exception as error:
                    log.error("notes failed: error=%s at %s", type(error).__name__, where(error))
            try:
                await reminders.run(today, send)
            except Exception as error:
                log.error(
                    "daily reminders failed: error=%s at %s", type(error).__name__, where(error)
                )
            runs = {today: [*done, moment]}  # only today's are kept
        await sleep(CHECK_EVERY)
