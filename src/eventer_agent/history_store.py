"""Chat history in the database (agent/history.py explains the format).

One Turn row per turn. Rows are kept until Jan 31 (history + eval material); Claude gets
the last `max_turns` of a chat that are still `in_history` (/reset hides them).
"""

from collections.abc import Sequence

from anthropic.types import MessageParam
from sqlalchemy import Engine
from sqlmodel import Session, col, delete, select, update

from eventer_agent.agent.history import MAX_TURNS, NewTurn
from eventer_agent.db import Turn, run_in_session


class DbHistory:
    def __init__(self, engine: Engine, max_turns: int = MAX_TURNS) -> None:
        self._engine = engine
        self._max_turns = max_turns

    async def messages(self, chat_id: int) -> list[MessageParam]:
        def read(session: Session) -> list[Turn]:
            newest_first = session.exec(
                select(Turn)
                .where(col(Turn.chat_id) == chat_id, col(Turn.in_history))
                .order_by(col(Turn.id).desc())
                .limit(self._max_turns)
            ).all()
            return list(reversed(newest_first))

        result: list[MessageParam] = []
        for turn in await run_in_session(self._engine, read):
            result.append({"role": "user", "content": turn.user_content})
            result.append({"role": "assistant", "content": turn.bot_text})
        return result

    async def add(self, chat_id: int, user_id: int, user_turn: MessageParam, bot_text: str) -> None:
        turn = Turn(
            chat_id=chat_id,
            telegram_user_id=user_id,
            user_content=user_turn["content"],
            bot_text=bot_text,
        )
        await run_in_session(self._engine, lambda session: session.add(turn))

    async def add_many(self, turns: Sequence[NewTurn]) -> None:
        """Several turns at once (the notices of one tap): one transaction, one round trip."""
        rows = [
            Turn(
                chat_id=turn.chat_id,
                telegram_user_id=turn.user_id,
                user_content=turn.user_turn["content"],
                bot_text=turn.bot_text,
            )
            for turn in turns
        ]
        # Abandoned at the caller's limit: notice turns are inserts that already skip the
        # recipients' locks; landing a moment late is harmless (CLAUDE.md).
        await run_in_session(
            self._engine, lambda session: session.add_all(rows), abandon_on_cancel=True
        )

    async def forget_chat(self, chat_id: int) -> None:
        """/reset: Claude starts over; the rows stay (eval material, deleted after Jan 31)."""
        await run_in_session(
            self._engine,
            lambda session: session.exec(
                update(Turn).where(col(Turn.chat_id) == chat_id).values(in_history=False)
            ),
        )

    async def forget_person(self, user_id: int) -> None:
        """/forget: every turn of this person, in every chat, deleted for good."""
        await run_in_session(
            self._engine,
            lambda session: session.exec(delete(Turn).where(col(Turn.telegram_user_id) == user_id)),
        )
