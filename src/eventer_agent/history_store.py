"""Chat history in the database (agent/history.py explains the format).

Every turn is two Message rows (the person's message as sent, the bot's text). Rows are
kept until Jan 31 (history + eval material), but Claude only gets the last `max_turns`.
"""

from collections.abc import Callable

import anyio
from anthropic.types import MessageParam
from sqlalchemy import Engine
from sqlmodel import Session, col, delete, select

from eventer_agent.agent.history import MAX_TURNS
from eventer_agent.db import Message


class DbHistory:
    def __init__(self, engine: Engine, max_turns: int = MAX_TURNS) -> None:
        self._engine = engine
        self._max_turns = max_turns

    async def _run[T](self, work: Callable[[Session], T]) -> T:
        def in_thread() -> T:
            with Session(self._engine, expire_on_commit=False) as session:
                result = work(session)
                session.commit()
                return result

        return await anyio.to_thread.run_sync(in_thread)

    async def messages(self, chat_id: int) -> list[MessageParam]:
        def read(session: Session) -> list[Message]:
            newest_first = session.exec(
                select(Message)
                .where(col(Message.chat_id) == chat_id)
                .order_by(col(Message.id).desc())
                .limit(self._max_turns * 2)
            ).all()
            return list(reversed(newest_first))

        rows = await self._run(read)
        while rows and rows[0].role != "user":  # never start with the bot's half of a turn
            rows.pop(0)
        return [{"role": row.role, "content": row.content} for row in rows]  # type: ignore[misc]

    async def add(self, chat_id: int, user_id: int, user_turn: MessageParam, bot_text: str) -> None:
        def save(session: Session) -> None:
            for role, content in (("user", user_turn["content"]), ("assistant", bot_text)):
                session.add(
                    Message(chat_id=chat_id, telegram_user_id=user_id, role=role, content=content)
                )

        await self._run(save)

    async def forget_chat(self, chat_id: int) -> None:
        await self._run(
            lambda session: session.exec(delete(Message).where(col(Message.chat_id) == chat_id))
        )

    async def forget_person(self, user_id: int) -> None:
        await self._run(
            lambda session: session.exec(
                delete(Message).where(col(Message.telegram_user_id) == user_id)
            )
        )
