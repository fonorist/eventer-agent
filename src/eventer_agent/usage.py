"""The daily message limit and what each answer cost (B4).

Every message that goes to Claude gets an `AnswerCost` row first - that row IS the count,
in the database, so the limit survives Render's sleep and restarts (a counter in memory
would start over every morning). The row is filled with the answer's tokens after, and
marked finished. An answer that never reached Claude (an outage, a planner that's down)
cost nothing: its row is removed, so a Claude outage doesn't use up anyone's day.

The count is checked and the row added in one transaction, but without a lock: two
messages of the same person at the very same moment (from two chats, B3) can both pass at
59 and end at 61. Fine for a party; one chat is already one message at a time.
"""

from collections.abc import Sequence
from datetime import date

from anthropic.types import Usage
from sqlalchemy import Engine, delete, func, update
from sqlmodel import Session, col, select

from eventer_agent.agent.texts import Lang
from eventer_agent.db import AnswerCost, run_in_session, utcnow

DAILY_MESSAGE_LIMIT = 60  # per person per day (Israel time); the owner has none
FORGOTTEN = 0  # who a row belongs to after /forget


def cache_writes(call: Usage) -> tuple[int, int]:
    """(5-minute, 1-hour) cache-write tokens of one call. Without the split (older API
    answers), everything counts as the default 5-minute lifetime."""
    split = call.cache_creation
    if split is None:
        return call.cache_creation_input_tokens or 0, 0
    return split.ephemeral_5m_input_tokens, split.ephemeral_1h_input_tokens


class DbUsage:
    def __init__(self, engine: Engine, *, model: str) -> None:
        self._engine = engine
        self._model = model  # the one model this deployment talks to (settings.model)

    async def take(
        self, *, user_id: int, chat_id: int, lang: Lang, day: date, limit: int | None
    ) -> int | None:
        """A place in today's count: the new row's id, or None if `limit` messages were
        already sent today (nothing is written then). limit=None: no limit, still counted."""

        def work(session: Session) -> int | None:
            if limit is not None:
                used = session.exec(
                    select(func.count())
                    .select_from(AnswerCost)
                    .where(col(AnswerCost.telegram_user_id) == user_id, col(AnswerCost.day) == day)
                ).one()
                if used >= limit:
                    return None
            row = AnswerCost(
                telegram_user_id=user_id, chat_id=chat_id, lang=lang, day=day, model=self._model
            )
            session.add(row)
            session.flush()
            return row.id

        return await run_in_session(self._engine, work)

    async def record(self, row_id: int, calls: Sequence[Usage]) -> None:
        """What the answer cost (one Usage per Claude call), and that it finished. No call
        at all = it cost nothing: the row goes, and the place in today's count with it."""

        def work(session: Session) -> None:
            if not calls:
                session.exec(delete(AnswerCost).where(col(AnswerCost.id) == row_id))
                return
            writes = [cache_writes(call) for call in calls]
            session.exec(
                update(AnswerCost)
                .where(col(AnswerCost.id) == row_id)
                .values(
                    claude_calls=len(calls),
                    input_tokens=sum(call.input_tokens for call in calls),
                    cache_read_tokens=sum(call.cache_read_input_tokens or 0 for call in calls),
                    cache_write_5m_tokens=sum(five for five, _ in writes),
                    cache_write_1h_tokens=sum(hour for _, hour in writes),
                    output_tokens=sum(call.output_tokens for call in calls),
                    finished_at=utcnow(),
                )
            )

        # Abandoned on a time limit (front.BOOKKEEPING_SECONDS): the reply is sent after this,
        # and a cost row written late is harmless.
        await run_in_session(self._engine, work, abandon_on_cancel=True)

    async def forget(self, user_id: int) -> None:
        """/forget: the rows stay (the party's cost) but no longer say whose they were."""

        def work(session: Session) -> None:
            session.exec(
                update(AnswerCost)
                .where(col(AnswerCost.telegram_user_id) == user_id)
                .values(telegram_user_id=FORGOTTEN, chat_id=FORGOTTEN)
            )

        await run_in_session(self._engine, work)
