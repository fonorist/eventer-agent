"""Patch notes after a deploy (George, 2026-12-23): the notes of every release (releases.py)
someone hasn't had yet go to everyone who is in at least one event, in their language, one
message per release - hosts also get the hosts' part. Run by the bot's own clock
(reminders.run_daily), so they go out between 10:00 and 21:00 Israel time: right after a
daytime deploy, or the next morning. A release deployed before the last one's notes went out
isn't lost (review): its notes come before the next ones (at most MAX_RELEASES), each in its
own message - each fits Telegram's limit on its own (a test), so a long release can't make
one big message fail on every run. Someone who joined AFTER a release was announced doesn't
get it (they got the welcome and /help instead).

Like the reminders: each person read with their own token - and only people still waiting
for a release are read at all; nothing to Claude; counts-only logs; a ReleaseSent row per
version written BEFORE the send (never twice, also across a deploy's two instances); a
surely refused send removes them (the next run tries again); a sent message goes into the
person's history as PLAIN text (with the tags, Claude would copy them into its own plain
answers), so Claude can answer "how do I use that?"."""

import html
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime

import anyio
from sqlalchemy import Engine, delete, func
from sqlmodel import Session, col, select

from eventer_agent.accounts import DbAccounts, Member
from eventer_agent.agent.errors import where
from eventer_agent.agent.history import History, NewTurn
from eventer_agent.agent.prompts import today_in_israel, user_turn
from eventer_agent.db import ReleaseSent, run_in_session
from eventer_agent.gateway.mcp_client import McpGateway
from eventer_agent.releases import RELEASES, Release, notes
from eventer_agent.reminders import (
    NOTED,
    PERSON_SECONDS,
    Claim,
    Reminder,
    RunResult,
    Send,
    deliver,
)

log = logging.getLogger(__name__)

MAX_RELEASES = 3  # skipped releases sent together: at most the newest this many


@dataclass(frozen=True)
class Due:
    member: Member
    notes: tuple[tuple[str, str], ...]  # (version, its message), oldest first

    @property
    def versions(self) -> tuple[str, ...]:
        return tuple(version for version, _ in self.notes)

    @property
    def text(self) -> str:  # all of them, for the preview
        return "\n\n".join(text for _, text in self.notes)


class Announcer:
    def __init__(
        self,
        engine: Engine,
        accounts: DbAccounts,
        gateway: McpGateway,
        history: History | None = None,
        *,
        releases: tuple[Release, ...] = RELEASES,
        owner_id: int | None = None,
    ) -> None:
        self._engine = engine
        self._accounts = accounts
        self._gateway = gateway
        self._history = history
        self._releases = tuple(r for r in releases if r.notify)[-MAX_RELEASES:]
        self._owner_id = owner_id

    async def due(self) -> tuple[list[Due], int]:
        """Who is waiting for which releases' notes (in an event, not had them, joined
        before they were announced), with the text; and how many couldn't be read."""
        if not self._releases:
            return [], 0
        had, first_sent = await self._sent()
        found: list[Due] = []
        unread = 0
        for member in await self._accounts.everyone():
            waiting = [
                r
                for r in self._releases
                if (r.version, member.telegram_user_id) not in had
                and not _joined_after(member, first_sent.get(r.version))
            ]
            if not waiting:
                continue  # nothing to read for them: no eventer-mcp call (review)
            try:
                with anyio.fail_after(PERSON_SECONDS):
                    events = await self._events(member)
            except Exception as error:
                unread += 1
                log.warning(
                    "notes: a person not read: error=%s at %s", type(error).__name__, where(error)
                )
                continue
            if not events:
                continue  # in no event: not "subscribed" to anything
            host = member.telegram_user_id == self._owner_id or any(
                e.get("my_role") == "host" for e in events
            )
            messages = tuple((r.version, notes(r, member.lang, host=host)) for r in waiting)
            found.append(Due(member, messages))
        return found, unread

    async def run(self, send: Send) -> RunResult:
        found, unread = await self.due()
        counts = {"sent": 0, "already": 0, "failed": unread, "maybe": 0, "blocked": 0}
        for due in found:
            member = due.member
            for version, text in due.notes:  # one message per release, oldest first
                claim = await self._claim(version, member.telegram_user_id)
                if claim != "claimed":
                    counts[claim] += 1
                    continue
                reminder = Reminder(
                    "notes", version, member.telegram_user_id, text, member.display_name
                )
                delivery = await deliver(send, reminder)
                counts[delivery] += 1
                if delivery == "failed":
                    await self._unclaim(version, member.telegram_user_id)
                elif delivery in ("sent", "maybe"):
                    await self._note(member, text)
        if found or unread:
            log.info(
                "release notes: sent=%s already=%s failed=%s maybe=%s blocked=%s",
                counts["sent"],
                counts["already"],
                counts["failed"],
                counts["maybe"],
                counts["blocked"],
            )
        return RunResult(**counts)

    async def _sent(self) -> tuple[set[tuple[str, int]], dict[str, datetime]]:
        """Who had which version, and when each version was first sent (one read)."""
        versions = [r.version for r in self._releases]

        def read(session: Session) -> tuple[set[tuple[str, int]], dict[str, datetime]]:
            rows = session.exec(
                select(ReleaseSent).where(col(ReleaseSent.version).in_(versions))
            ).all()
            firsts = session.exec(
                select(ReleaseSent.version, func.min(ReleaseSent.sent_at))
                .where(col(ReleaseSent.version).in_(versions))
                .group_by(col(ReleaseSent.version))
            ).all()
            return {(r.version, r.telegram_user_id) for r in rows}, dict(firsts)

        return await run_in_session(self._engine, read)

    async def _events(self, member: Member) -> list[dict[str, object]]:
        async with self._gateway.connect(member.token) as mcp:
            outcome = await mcp.call("list_my_events", {})
        if outcome.is_error:
            raise RuntimeError("list_my_events refused")
        return json.loads(outcome.text).get("events") or []

    async def _claim(self, version: str, user_id: int) -> Claim:
        def work(session: Session) -> Claim:
            if session.get(ReleaseSent, (version, user_id)) is not None:
                return "already"
            session.add(ReleaseSent(version=version, telegram_user_id=user_id))
            session.commit()
            return "claimed"

        try:
            return await run_in_session(self._engine, work)
        except Exception as error:  # the database, or the other instance inserting it first
            log.warning("notes not claimed: error=%s", type(error).__name__)
            return "failed"

    async def _unclaim(self, version: str, user_id: int) -> None:
        def work(session: Session) -> None:
            session.exec(
                delete(ReleaseSent).where(
                    col(ReleaseSent.version) == version,
                    col(ReleaseSent.telegram_user_id) == user_id,
                )
            )
            session.commit()

        try:
            await run_in_session(self._engine, work)
        except Exception as error:
            log.warning("notes not unclaimed: error=%s", type(error).__name__)

    async def _note(self, member: Member, text: str) -> None:
        """Into their history as plain text (review: with the tags, Claude would copy <i>…</i>
        into its own answers, which are sent as plain text)."""
        if self._history is None:
            return
        turn = user_turn(
            name=member.display_name, today=today_in_israel(), chat="private", text=NOTED
        )
        try:
            await self._history.add_many(
                [NewTurn(member.telegram_user_id, member.telegram_user_id, turn, plain(text))]
            )
        except Exception as error:
            log.warning("notes not noted: error=%s", type(error).__name__)


TAG = re.compile(r"<[^>]+>")


def plain(text: str) -> str:
    """Telegram HTML without its tags, as a person reads it."""
    return html.unescape(TAG.sub("", text))


def _joined_after(member: Member, first_sent: datetime | None) -> bool:
    """Their account is newer than the release's first announcement (both read back from the
    same database, so both are naive or both aware)."""
    if first_sent is None or member.joined_at is None:
        return False
    joined, first = member.joined_at, first_sent
    if (joined.tzinfo is None) != (first.tzinfo is None):
        joined, first = joined.replace(tzinfo=None), first.replace(tzinfo=None)
    return joined > first
