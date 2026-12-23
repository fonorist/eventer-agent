"""Who has an account here: Telegram user -> their eventer user, token and display name.
Also the sign-ups in progress (`Signup`), step by step (front.py drives the steps).

Outside agent/ because it needs the database and the encryption, which the agent
shouldn't import. Tokens are only ever stored encrypted (crypto.TokenBox).
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import Engine, update
from sqlmodel import Session, col, delete, select

from eventer_agent.agent.conversation import Account
from eventer_agent.agent.texts import Lang, known_lang
from eventer_agent.crypto import TokenBox
from eventer_agent.db import (
    EventTrack,
    Person,
    PersonLang,
    ReleaseSent,
    ReminderSent,
    Signup,
    run_in_session,
    utcnow,
)


@dataclass(frozen=True)
class PendingSignup:
    invite_code: str | None  # None: the owner, or a refused code (needs a new link)
    proposed_name: str | None = None  # typed, waiting for "Yes"
    proposal: int = 0  # the number the "Yes" button must carry
    # Once the eventer user exists (name chosen, not joined yet):
    display_name: str | None = None
    eventer_user_id: str | None = None
    token: str | None = field(default=None, repr=False)

    @property
    def has_eventer_user(self) -> bool:
        return self.token is not None


class NoSignup(Exception):
    """A step was asked for someone who isn't signing up (any more)."""


@dataclass(frozen=True)
class Member:
    """Someone with an account, as the daily reminders need them (B9)."""

    telegram_user_id: int
    eventer_user_id: str
    display_name: str
    lang: Lang
    token: str = field(repr=False)  # their eventer-mcp token: a secret
    joined_at: datetime | None = None  # when the account was made (patch notes: announce.py)


@dataclass(frozen=True)
class Contact:
    """Someone the bot can message on its own: their Telegram id (= their private chat),
    the name the others see, and the language they last wrote in."""

    telegram_user_id: int
    display_name: str
    lang: Lang


class DbAccounts:
    def __init__(self, engine: Engine, box: TokenBox) -> None:
        self._engine = engine
        self._box = box

    async def account_for(self, user_id: int) -> Account | None:
        person = await run_in_session(self._engine, lambda session: session.get(Person, user_id))
        if person is None:
            return None
        token = self._box.unlock(person.token_encrypted)
        return Account(token=token, display_name=person.display_name)

    async def set_lang(self, user_id: int, lang: Lang) -> None:
        """Remember the language this person writes in (for the bot's own messages)."""

        def save(session: Session) -> None:
            session.merge(PersonLang(telegram_user_id=user_id, lang=lang, updated_at=utcnow()))

        await run_in_session(self._engine, save)

    async def everyone(self) -> list[Member]:
        """Everyone with an account, with their token (B9's daily reminders read each
        person's own events with it). Never logged; the tokens stay in memory."""

        def read(session: Session) -> list[Member]:
            langs = {row.telegram_user_id: row.lang for row in session.exec(select(PersonLang))}
            return [
                Member(
                    telegram_user_id=person.telegram_user_id,
                    eventer_user_id=person.eventer_user_id,
                    display_name=person.display_name,
                    lang=known_lang(langs.get(person.telegram_user_id, "en")),
                    token=self._box.unlock(person.token_encrypted),
                    joined_at=person.created_at,
                )
                for person in session.exec(select(Person).order_by(col(Person.telegram_user_id)))
            ]

        return await run_in_session(self._engine, read)

    async def contacts(self, eventer_user_ids: Iterable[str]) -> dict[str, Contact]:
        """eventer user id -> the Telegram person behind it. Eventer users nobody here has an
        account for (the host's own guests elsewhere, someone who /forgot) are left out."""
        wanted = set(eventer_user_ids)

        def read(session: Session) -> dict[str, Contact]:
            if not wanted:
                return {}
            people = session.exec(
                select(Person).where(col(Person.eventer_user_id).in_(wanted))
            ).all()
            langs = {
                row.telegram_user_id: row.lang
                for row in session.exec(
                    select(PersonLang).where(
                        col(PersonLang.telegram_user_id).in_([p.telegram_user_id for p in people])
                    )
                )
            }
            return {
                person.eventer_user_id: Contact(
                    person.telegram_user_id,
                    person.display_name,
                    known_lang(langs.get(person.telegram_user_id, "en")),
                )
                for person in people
            }

        # A pure read: stopping at the caller's limit is always harmless (notices.py).
        return await run_in_session(self._engine, read, abandon_on_cancel=True)

    # --- sign-up steps ---------------------------------------------------------------------

    async def signup_of(self, user_id: int) -> PendingSignup | None:
        row = await run_in_session(self._engine, lambda session: session.get(Signup, user_id))
        if row is None:
            return None
        return PendingSignup(
            invite_code=row.invite_code,
            proposed_name=row.proposed_name,
            proposal=row.proposal,
            display_name=row.display_name,
            eventer_user_id=row.eventer_user_id,
            token=None if row.token_encrypted is None else self._box.unlock(row.token_encrypted),
        )

    async def start_signup(self, user_id: int, invite_code: str | None) -> None:
        """Begin (or continue) a sign-up. A newer link replaces the code; a name or an
        eventer user from an earlier try is kept."""

        def save(session: Session) -> None:
            row = session.get(Signup, user_id) or Signup(telegram_user_id=user_id)
            row.invite_code = invite_code
            session.add(row)

        await run_in_session(self._engine, save)

    async def propose_name(self, user_id: int, name: str | None) -> int:
        """Remember a typed name until "Yes" (None: asked again). Returns its number; every
        call gets a new one, so an older "Yes" button stops working."""

        def save(session: Session) -> int:
            row = session.get(Signup, user_id)
            if row is None:
                raise NoSignup
            row.proposed_name = name
            row.proposal += 1
            session.add(row)
            return row.proposal

        return await run_in_session(self._engine, save)

    async def set_eventer_user(
        self, user_id: int, *, display_name: str, eventer_user_id: str, token: str
    ) -> None:
        """The eventer user exists now (not joined yet): keep it with the sign-up."""

        def save(session: Session) -> None:
            row = session.get(Signup, user_id)
            if row is None:
                raise NoSignup
            row.display_name = display_name
            row.eventer_user_id = eventer_user_id
            row.token_encrypted = self._box.lock(token)
            row.proposed_name = None
            session.add(row)

        await run_in_session(self._engine, save)

    async def drop_invite(self, user_id: int) -> None:
        """The server refused the code: wait for a new link (keeping the eventer user)."""

        def save(session: Session) -> None:
            row = session.get(Signup, user_id)
            if row is not None:
                row.invite_code = None
                session.add(row)

        await run_in_session(self._engine, save)

    async def finish_signup(self, user_id: int) -> Account:
        """The account, from the sign-up's eventer user (after a successful join, or for
        the owner). The sign-up ends."""

        def save(session: Session) -> Person:
            row = session.get(Signup, user_id)
            if row is None or row.token_encrypted is None or row.eventer_user_id is None:
                raise NoSignup
            person = Person(
                telegram_user_id=user_id,
                eventer_user_id=row.eventer_user_id,
                display_name=row.display_name or "",
                token_encrypted=row.token_encrypted,
            )
            session.add(person)
            session.delete(row)
            return person

        person = await run_in_session(self._engine, save)
        return Account(
            token=self._box.unlock(person.token_encrypted), display_name=person.display_name
        )

    async def forget(self, user_id: int) -> None:
        """Delete the account, any sign-up, and who added which song. The eventer user
        stays on eventer-mcp (the party's books must stay right); see PLAN "P1 asks" for
        revoking it there."""

        def remove(session: Session) -> None:
            session.exec(delete(Person).where(col(Person.telegram_user_id) == user_id))
            session.exec(delete(Signup).where(col(Signup.telegram_user_id) == user_id))
            session.exec(delete(PersonLang).where(col(PersonLang.telegram_user_id) == user_id))
            # their songs stay in the playlist (the host can still take them out), but no
            # longer say whose they were
            session.exec(
                update(EventTrack).where(col(EventTrack.added_by) == user_id).values(added_by=None)
            )
            # which reminders they got (B9): their Telegram id, per event and day
            session.exec(delete(ReminderSent).where(col(ReminderSent.telegram_user_id) == user_id))
            session.exec(delete(ReleaseSent).where(col(ReleaseSent.telegram_user_id) == user_id))

        await run_in_session(self._engine, remove)
