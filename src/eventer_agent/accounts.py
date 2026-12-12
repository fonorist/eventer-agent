"""Who has an account here: Telegram user -> their eventer user, token and display name.

The conversation only asks `account_for(user_id)` (the `Accounts` protocol, next to it in
agent/conversation.py). This module is outside agent/ because it needs the database and
the encryption, which the agent shouldn't import.

Also keeps sign-ups in progress (`Signup`): opened the bot, still has to give a name.

Database calls are blocking (SQLAlchemy), so each runs in a worker thread: a slow Neon
round trip must not stop the bot from answering others.
"""

from collections.abc import Callable
from dataclasses import dataclass

import anyio
from sqlalchemy import Engine
from sqlmodel import Session, col, delete

from eventer_agent.agent.conversation import Account
from eventer_agent.crypto import TokenBox
from eventer_agent.db import Person, Signup


@dataclass(frozen=True)
class PendingSignup:
    invite_code: str | None  # None: the owner, signing up to create an event
    proposed_name: str | None = None  # typed, waiting for "Yes"


class DbAccounts:
    def __init__(self, engine: Engine, box: TokenBox) -> None:
        self._engine = engine
        self._box = box

    async def _run[T](self, work: Callable[[Session], T]) -> T:
        def in_thread() -> T:
            with Session(self._engine, expire_on_commit=False) as session:
                result = work(session)
                session.commit()
                return result

        return await anyio.to_thread.run_sync(in_thread)

    async def account_for(self, user_id: int) -> Account | None:
        person = await self._run(lambda session: session.get(Person, user_id))
        if person is None:
            return None
        return Account(
            token=self._box.unlock(person.token_encrypted), display_name=person.display_name
        )

    async def add(
        self, user_id: int, *, eventer_user_id: str, display_name: str, token: str
    ) -> Account:
        """Save a new account (the eventer user already exists) and end the sign-up."""
        person = Person(
            telegram_user_id=user_id,
            eventer_user_id=eventer_user_id,
            display_name=display_name,
            token_encrypted=self._box.lock(token),
        )

        def save(session: Session) -> None:
            session.add(person)
            session.exec(delete(Signup).where(col(Signup.telegram_user_id) == user_id))

        await self._run(save)
        return Account(token=token, display_name=display_name)

    async def start_signup(self, user_id: int, invite_code: str | None) -> None:
        """Remember that this person is signing up (a newer link replaces an older one)."""
        await self._run(
            lambda session: session.merge(Signup(telegram_user_id=user_id, invite_code=invite_code))
        )

    async def signup_of(self, user_id: int) -> PendingSignup | None:
        signup = await self._run(lambda session: session.get(Signup, user_id))
        if signup is None:
            return None
        return PendingSignup(invite_code=signup.invite_code, proposed_name=signup.proposed_name)

    async def propose_name(self, user_id: int, name: str | None) -> None:
        """Remember a typed name until it's confirmed (None: asked again)."""

        def save(session: Session) -> None:
            signup = session.get(Signup, user_id)
            if signup is not None:
                signup.proposed_name = name
                session.add(signup)

        await self._run(save)

    async def forget(self, user_id: int) -> None:
        """Delete the account and any sign-up. The eventer user stays on eventer-mcp (the
        party's books must stay right); without the token nobody can act as it."""

        def remove(session: Session) -> None:
            session.exec(delete(Person).where(col(Person.telegram_user_id) == user_id))
            session.exec(delete(Signup).where(col(Signup.telegram_user_id) == user_id))

        await self._run(remove)
