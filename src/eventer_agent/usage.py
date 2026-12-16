"""The daily message limit and what each answer cost (B4).

Every message that goes to Claude gets an `AnswerCost` row first - that row IS the count,
in the database, so the limit survives Render's sleep and restarts (a counter in memory
would start over every morning). The row is filled with the answer's tokens after.

The count is checked and the row added in one transaction, but without a lock: two
messages of the same person at the very same moment (from two chats, B3) can both pass at
59 and end at 61. Fine for a party; one chat is already one message at a time.
"""

from collections.abc import Sequence
from datetime import date

from anthropic.types import Usage
from sqlalchemy import Engine, func, update
from sqlmodel import Session, col, select

from eventer_agent.db import AnswerCost, run_in_session

DAILY_MESSAGE_LIMIT = 60  # per person per day (Israel time); the owner has none
FORGOTTEN = 0  # who a row belongs to after /forget


class DbUsage:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    async def take(self, *, user_id: int, chat_id: int, day: date, limit: int | None) -> int | None:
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
            row = AnswerCost(telegram_user_id=user_id, chat_id=chat_id, day=day)
            session.add(row)
            session.flush()
            return row.id

        return await run_in_session(self._engine, work)

    async def record(self, row_id: int, calls: Sequence[Usage]) -> None:
        """What the answer cost: one Usage per Claude call (none if it failed before)."""

        def work(session: Session) -> None:
            session.exec(
                update(AnswerCost)
                .where(col(AnswerCost.id) == row_id)
                .values(
                    claude_calls=len(calls),
                    input_tokens=sum(call.input_tokens for call in calls),
                    cache_read_tokens=sum(call.cache_read_input_tokens or 0 for call in calls),
                    cache_write_tokens=sum(call.cache_creation_input_tokens or 0 for call in calls),
                    output_tokens=sum(call.output_tokens for call in calls),
                )
            )

        await run_in_session(self._engine, work)

    async def forget(self, user_id: int) -> None:
        """/forget: the rows stay (the party's cost) but no longer say whose they were."""

        def work(session: Session) -> None:
            session.exec(
                update(AnswerCost)
                .where(col(AnswerCost.telegram_user_id) == user_id)
                .values(telegram_user_id=FORGOTTEN, chat_id=FORGOTTEN)
            )

        await run_in_session(self._engine, work)
