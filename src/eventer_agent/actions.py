"""Actions waiting for the person's tap (B4 confirmations), in the database: a free Render
service sleeps and restarts, and the tap may come minutes later.

Only the newest proposal in a chat can be confirmed (a new one replaces the old: the
conversation has moved on), for ACTION_BUTTON_SECONDS. `take` moves a row out of
"waiting" in one UPDATE, so a double tap - or a tap racing a newer proposal - runs it at
most once.
"""

from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal

from sqlalchemy import Engine, delete, update
from sqlmodel import Session, col, select

from eventer_agent.agent.loop import Proposal
from eventer_agent.db import PendingAction, run_in_session, utcnow

ACTION_BUTTON_SECONDS = 15 * 60
Decision = Literal["confirmed", "cancelled"]


@dataclass(frozen=True)
class TakenAction:
    tool: str
    arguments: dict[str, Any]


class DbActions:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    async def propose(self, *, user_id: int, chat_id: int, proposal: Proposal) -> int:
        """Store the proposal; older waiting ones in this chat are replaced. Its id goes on
        the buttons."""

        def work(session: Session) -> int:
            session.exec(
                update(PendingAction)
                .where(
                    col(PendingAction.chat_id) == chat_id,
                    col(PendingAction.state) == "waiting",
                )
                .values(state="replaced", decided_at=utcnow())
            )
            row = PendingAction(
                telegram_user_id=user_id,
                chat_id=chat_id,
                tool=proposal.tool,
                arguments=proposal.arguments,
            )
            session.add(row)
            session.flush()
            assert row.id is not None
            return row.id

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
            return TakenAction(tool=row.tool, arguments=dict(row.arguments))

        return await run_in_session(self._engine, work)

    async def forget(self, user_id: int) -> None:
        """/forget: their proposals hold amounts and names."""

        def work(session: Session) -> None:
            session.exec(
                delete(PendingAction).where(col(PendingAction.telegram_user_id) == user_id)
            )

        await run_in_session(self._engine, work)
