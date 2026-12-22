"""Actions waiting for the person's tap (B4 confirmations), in the database: a free Render
service sleeps and restarts, and the tap may come minutes later.

One row = one button = the confirm-first calls of one step (up to loop.MAX_BATCH), run in
order on the tap. `arguments` holds the list of calls, each with the bot's line for it
(shown again with ✅ / ❌ after the tap); `tool` the comma-joined names (logs, the startup
note). A row from before (a single call's arguments as a dict) still reads as one call.

Only the newest proposal in a chat can be confirmed (a new one replaces the old: the
conversation has moved on), for ACTION_BUTTON_SECONDS. `take` moves a row out of
"waiting" in one UPDATE, so a double tap - or a tap racing a newer proposal - runs it at
most once.
"""

from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal

from sqlalchemy import Engine, delete, func, update
from sqlmodel import Session, col, select

from eventer_agent.agent.loop import Proposal
from eventer_agent.agent.texts import Lang, known_lang, tool_words
from eventer_agent.db import PendingAction, run_in_session, utcnow

ACTION_BUTTON_SECONDS = 15 * 60
Decision = Literal["confirmed", "cancelled"]
Outcome = Literal["done", "partial", "refused", "unknown"]  # partial: some refused


@dataclass(frozen=True)
class TakenCall:
    tool: str
    arguments: dict[str, Any]
    line: str  # the bot's line the person saw for it


@dataclass(frozen=True)
class TakenAction:
    id: int
    calls: tuple[TakenCall, ...]
    lang: Lang  # the language its lines were written in: the reply after the tap uses it

    @property
    def tools(self) -> list[str]:
        return [call.tool for call in self.calls]


def _calls_of(tool: str, stored: Any, lang: Lang = "en") -> tuple[TakenCall, ...]:
    if isinstance(stored, dict):  # a row from before batches: one call (no stored line)
        words = tool_words(tool, lang)
        return (TakenCall(tool, dict(stored), words[:1].upper() + words[1:]),)
    return tuple(
        TakenCall(item["tool"], dict(item["arguments"]), item.get("line", item["tool"]))
        for item in stored
    )


DOUBLE_TAP_SECONDS = 60


class DbActions:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    async def propose(
        self, *, user_id: int, chat_id: int, lang: Lang, proposal: Proposal, lines: list[str]
    ) -> tuple[int, bool]:
        """Store the proposal; this person's older waiting ones in this chat are replaced.
        (Its id - goes on the buttons -, and whether a still-live button was replaced.)"""

        def work(session: Session) -> tuple[int, bool]:
            oldest = utcnow() - timedelta(seconds=ACTION_BUTTON_SECONDS)
            live = session.exec(
                select(func.count())
                .select_from(PendingAction)
                .where(
                    col(PendingAction.chat_id) == chat_id,
                    col(PendingAction.telegram_user_id) == user_id,
                    col(PendingAction.state) == "waiting",
                    col(PendingAction.created_at) >= oldest,
                )
            ).one()
            session.exec(
                update(PendingAction)
                .where(
                    col(PendingAction.chat_id) == chat_id,
                    col(PendingAction.telegram_user_id) == user_id,
                    col(PendingAction.state) == "waiting",
                )
                .values(state="replaced", decided_at=utcnow())
            )
            row = PendingAction(
                telegram_user_id=user_id,
                chat_id=chat_id,
                lang=lang,
                tool=",".join(proposal.tools),
                arguments=[
                    {"tool": call.tool, "arguments": call.arguments, "line": line}
                    for call, line in zip(proposal.calls, lines, strict=True)
                ],
            )
            session.add(row)
            session.flush()
            if row.id is None:  # the database always gives one on flush
                raise RuntimeError("the new action got no id")
            return row.id, live > 0

        return await run_in_session(self._engine, work)

    async def take(self, action_id: int, *, user_id: int, decision: Decision) -> TakenAction | None:
        """The action, if this person's tap may still decide it (theirs, waiting, not too
        old) - now decided. None: an old, used, replaced or someone else's button."""

        def work(session: Session) -> TakenAction | None:
            oldest = utcnow() - timedelta(seconds=ACTION_BUTTON_SECONDS)
            taken = session.exec(
                update(PendingAction)
                .where(
                    col(PendingAction.id) == action_id,
                    col(PendingAction.telegram_user_id) == user_id,
                    col(PendingAction.state) == "waiting",
                    col(PendingAction.created_at) >= oldest,
                )
                .values(state=decision, decided_at=utcnow())
            )
            if taken.rowcount != 1:
                return None
            row = session.exec(
                select(PendingAction).where(col(PendingAction.id) == action_id)
            ).one()
            lang = known_lang(row.lang)
            return TakenAction(action_id, _calls_of(row.tool, row.arguments, lang), lang)

        return await run_in_session(self._engine, work)

    async def decided_lately(self, action_id: int, *, user_id: int) -> bool:
        """Whether this person decided this action in the last DOUBLE_TAP_SECONDS: a second
        tap on the same button (or Telegram sending the tap twice) - answered by nothing,
        never by "that button has expired" right after "Done ✅"."""

        def work(session: Session) -> bool:
            recent = utcnow() - timedelta(seconds=DOUBLE_TAP_SECONDS)
            row = session.exec(
                select(PendingAction).where(
                    col(PendingAction.id) == action_id,
                    col(PendingAction.telegram_user_id) == user_id,
                    col(PendingAction.state).in_(("confirmed", "cancelled")),
                    col(PendingAction.decided_at) >= recent,
                )
            ).first()
            return row is not None

        return await run_in_session(self._engine, work)

    async def finish(self, action_id: int, outcome: Outcome) -> None:
        """How a confirmed call ended. Never written = a restart cut it off (part 2(a))."""

        def work(session: Session) -> None:
            session.exec(
                update(PendingAction)
                .where(col(PendingAction.id) == action_id)
                .values(outcome=outcome, finished_at=utcnow())
            )

        # Abandoned on the caller's time limit: a late outcome write is harmless.
        await run_in_session(self._engine, work, abandon_on_cancel=True)

    async def waiting_lines(self, *, chat_id: int, user_id: int) -> list[str]:
        """The bot's lines of this person's live button in this chat (none if there's none).
        Per PERSON, not per chat: in a group (B3), A's waiting payment must never reach B's
        note - Claude would propose it again under B's button and B's token."""

        def work(session: Session) -> list[str]:
            oldest = utcnow() - timedelta(seconds=ACTION_BUTTON_SECONDS)
            row = session.exec(
                select(PendingAction)
                .where(
                    col(PendingAction.chat_id) == chat_id,
                    col(PendingAction.telegram_user_id) == user_id,
                    col(PendingAction.state) == "waiting",
                    col(PendingAction.created_at) >= oldest,
                )
                .order_by(col(PendingAction.id).desc())
            ).first()
            if row is None:
                return []
            return [c.line for c in _calls_of(row.tool, row.arguments, known_lang(row.lang))]

        return await run_in_session(self._engine, work)

    async def forget(self, user_id: int) -> None:
        """/forget: their proposals hold amounts and names."""

        def work(session: Session) -> None:
            session.exec(
                delete(PendingAction).where(col(PendingAction.telegram_user_id) == user_id)
            )

        await run_in_session(self._engine, work)
