"""Patch notes after a deploy (George, 2026-12-23): the newest release's notes
(releases.py) go to everyone who is in at least one event, in their language, once - hosts
also get the hosts' part. Run by the bot's own clock (reminders.run_daily), so they go out
between 10:00 and 21:00 Israel time: right after a daytime deploy, or the next morning.

Like the reminders: each person read with their own token, nothing to Claude, counts-only
logs; a ReleaseSent row is written BEFORE the send (never twice, also across a deploy's two
instances); a surely refused send removes it (the next run tries again); a sent message goes
into the person's history, so Claude can answer "how do I use that?"."""

import json
import logging

import anyio
from sqlalchemy import Engine, delete
from sqlmodel import Session, col

from eventer_agent.accounts import DbAccounts, Member
from eventer_agent.agent.errors import where
from eventer_agent.agent.history import History, NewTurn
from eventer_agent.agent.prompts import today_in_israel, user_turn
from eventer_agent.db import ReleaseSent, run_in_session
from eventer_agent.gateway.mcp_client import McpGateway
from eventer_agent.releases import Release, newest, notes
from eventer_agent.reminders import NOTED, PERSON_SECONDS, Reminder, RunResult, Send, deliver

log = logging.getLogger(__name__)


class Announcer:
    def __init__(
        self,
        engine: Engine,
        accounts: DbAccounts,
        gateway: McpGateway,
        history: History | None = None,
        *,
        release: Release | None = None,
        owner_id: int | None = None,
    ) -> None:
        self._engine = engine
        self._accounts = accounts
        self._gateway = gateway
        self._history = history
        self._release = release or newest()
        self._owner_id = owner_id

    async def due(self) -> tuple[list[tuple[Member, str]], int]:
        """(person, their notes) for everyone in an event who hasn't had them, and how many
        couldn't be read. Nothing for a quiet release (notify=False)."""
        if not self._release.notify:
            return [], 0
        found: list[tuple[Member, str]] = []
        unread = 0
        for member in await self._accounts.everyone():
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
            found.append((member, notes(self._release, member.lang, host=host)))
        return found, unread

    async def run(self, send: Send) -> RunResult:
        found, unread = await self.due()
        counts = {"sent": 0, "already": 0, "failed": unread, "maybe": 0, "blocked": 0}
        version = self._release.version
        for member, text in found:
            claim = await self._claim(version, member.telegram_user_id)
            if claim != "claimed":
                counts[claim] += 1
                continue
            reminder = Reminder(
                "digest", version, member.telegram_user_id, text, member.display_name
            )
            delivery = await deliver(send, reminder)
            counts[delivery] += 1
            if delivery == "failed":
                await self._unclaim(version, member.telegram_user_id)
            elif delivery in ("sent", "maybe"):
                await self._note(member, text)
        if found or unread:
            log.info(
                "release notes %s: sent=%s already=%s failed=%s maybe=%s blocked=%s",
                version,
                counts["sent"],
                counts["already"],
                counts["failed"],
                counts["maybe"],
                counts["blocked"],
            )
        return RunResult(**counts)

    async def _events(self, member: Member) -> list[dict[str, object]]:
        async with self._gateway.connect(member.token) as mcp:
            outcome = await mcp.call("list_my_events", {})
        if outcome.is_error:
            raise RuntimeError("list_my_events refused")
        return json.loads(outcome.text).get("events") or []

    async def _claim(self, version: str, user_id: int) -> str:
        def work(session: Session) -> str:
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
        if self._history is None:
            return
        turn = user_turn(
            name=member.display_name, today=today_in_israel(), chat="private", text=NOTED
        )
        try:
            await self._history.add_many(
                [NewTurn(member.telegram_user_id, member.telegram_user_id, turn, text)]
            )
        except Exception as error:
            log.warning("notes not noted: error=%s", type(error).__name__)
