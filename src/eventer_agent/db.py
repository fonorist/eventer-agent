"""The bot's own database: who has an account, chat history, and sign-ups in progress.

Locally a SQLite file (~/.eventer-agent/agent.db); in production Neon Postgres. Tables
are created at startup (`init_db`). There are no migrations: the bot runs for one party,
and a new table (B4's usage rows) is simply created next to the old ones. A change to an
EXISTING table needs a migration or a fresh database - decide then. Until the first deploy
(B5) a changed table only means deleting the local file (~/.eventer-agent/agent.db); after
it, the Neon database holds real guests: never change a table there without a plan.

What's in here is private (names, messages, encrypted tokens): never log row contents.
"""

from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import anyio
from sqlalchemy import JSON, BigInteger, Column, Engine, Index
from sqlalchemy.orm import registry
from sqlmodel import Field, Session, SQLModel, create_engine


def utcnow() -> datetime:
    return datetime.now(UTC)


class AgentTable(SQLModel, registry=registry()):
    """Base of the bot's tables, with its OWN metadata: eventer-mcp (installed for the
    tests) registers its tables in SQLModel's shared metadata, and `init_db` must never
    create those here."""


class Person(AgentTable, table=True):
    """A Telegram user with an account: their own eventer user and its token."""

    telegram_user_id: int = Field(
        sa_column=Column(BigInteger, primary_key=True, autoincrement=False)
    )
    eventer_user_id: str
    display_name: str  # what the others see; set once at sign-up
    token_encrypted: str  # Fernet (crypto.TokenBox) - never the plain token
    created_at: datetime = Field(default_factory=utcnow)


class Signup(AgentTable, table=True):
    """Someone signing up: opened the bot, hasn't got an account yet. Kept in the
    database, not in memory: a free Render service sleeps and restarts, and the person may
    answer an hour later. Steps (front.py): name -> eventer user -> join -> Person."""

    telegram_user_id: int = Field(
        sa_column=Column(BigInteger, primary_key=True, autoincrement=False)
    )
    invite_code: str | None = None  # None: the owner, or a refused code (needs a new link)
    # A typed name waiting for "Yes", and its number: the "Yes" button carries the number,
    # so a "Yes" under an OLDER question can't confirm a newer name.
    proposed_name: str | None = None
    proposal: int = 0
    # Set once the eventer user exists. Kept for the next try if the join is refused or
    # fails, so retries never pile up eventer users (each with its own wrong-code limit).
    display_name: str | None = None
    eventer_user_id: str | None = None
    token_encrypted: str | None = None
    created_at: datetime = Field(default_factory=utcnow)


class Turn(AgentTable, table=True):
    """One chat turn: the person's message exactly as Claude got it (agent/history.py) and
    the bot's final text. One row per turn, so turns of two people answered at the same
    time can't interleave. Kept until Jan 31 for history and eval material; /reset only
    hides a chat's turns from Claude, /forget deletes a person's rows."""

    id: int | None = Field(default=None, primary_key=True)
    chat_id: int = Field(sa_column=Column(BigInteger, index=True, nullable=False))
    telegram_user_id: int = Field(sa_column=Column(BigInteger, index=True, nullable=False))
    user_content: Any = Field(sa_column=Column(JSON, nullable=False))  # JSON keeps key order
    bot_text: str
    in_history: bool = True  # False after /reset: kept for evals, not shown to Claude
    created_at: datetime = Field(default_factory=utcnow)


class PersonLang(AgentTable, table=True):
    """The language a person last wrote in (texts.Lang), for messages the bot sends them
    on its own (B4c: "Dana recorded that she paid you"). Its own table: Person is already
    in production, and tables are never changed (see above). /forget deletes it."""

    telegram_user_id: int = Field(
        sa_column=Column(BigInteger, primary_key=True, autoincrement=False)
    )
    lang: str
    updated_at: datetime = Field(default_factory=utcnow)


class SpotifyLink(AgentTable, table=True):
    """The host's Spotify account, connected once with /spotify (S1): its refresh token,
    ENCRYPTED like the guests' eventer tokens. One row (id 1); connecting again replaces
    it. Whoever has the refresh token can change the host's playlists."""

    id: int = Field(default=1, primary_key=True)
    refresh_token_encrypted: str
    # Whose Spotify it is (GET /me): connecting a DIFFERENT account forgets the playlists
    spotify_user_id: str | None = None
    # When Spotify refused the saved login (revoked): /spotify offers the button again
    revoked_at: datetime | None = None
    updated_at: datetime = Field(default_factory=utcnow)


class EventPlaylist(AgentTable, table=True):
    """The shared playlist of one event (S1), made in the host's account on the first
    song: "<event title> Playlist"."""

    event_id: str = Field(primary_key=True)
    playlist_id: str
    url: str
    created_at: datetime = Field(default_factory=utcnow)


class EventTrack(AgentTable, table=True):
    """A song the bot added to an event's playlist: the same song isn't added twice, and
    whoever added it (or the event's host) can take it out again."""

    event_id: str = Field(primary_key=True)
    track_id: str = Field(primary_key=True)
    label: str = ""  # "Despacito – Luis Fonsi": to remove it by name
    # who added it: their Telegram user id (music/tools.py); NULL after their /forget
    added_by: int | None = Field(default=None, sa_column=Column(BigInteger, nullable=True))
    added_at: datetime = Field(default_factory=utcnow)


class AnswerCost(AgentTable, table=True):
    """One message that went to Claude (B4): it counts toward the person's daily limit,
    and holds what the answer cost in tokens. Written BEFORE Claude is called (an "answer
    started" mark) and finished after (`finished_at`). A row never finished = an answer a
    restart cut off (Render gives 30 s on a deploy): B4 part 2 tells those people at
    startup that something may have been done - hence chat_id + lang. An answer that never
    reached Claude costs nothing and its row is removed (usage.py). No text here - only
    who, when and how many tokens. /forget blanks who (the totals stay for the party's cost).

    The columns are final before the first deploy: there are no migrations (see above), so
    everything part 2 (prices, /stats, the startup note) and B10 (models) need is here."""

    __table_args__ = (Index("ix_answercost_person_day", "telegram_user_id", "day"),)

    id: int | None = Field(default=None, primary_key=True)
    telegram_user_id: int = Field(sa_column=Column(BigInteger, nullable=False))
    chat_id: int = Field(sa_column=Column(BigInteger, nullable=False))
    lang: str  # the person's language at the time (texts.Lang): for the startup note
    day: date  # in Israel: the daily limit restarts at midnight there
    model: str  # prices differ per model; B10 compares models
    claude_calls: int = 0
    input_tokens: int = 0  # not cached
    cache_read_tokens: int = 0
    # Cache writes cost differently by lifetime (part 2 may use the 1-hour one).
    cache_write_5m_tokens: int = 0
    cache_write_1h_tokens: int = 0
    output_tokens: int = 0
    created_at: datetime = Field(default_factory=utcnow)  # the answer started
    finished_at: datetime | None = None  # None: still running, or cut off by a restart


class PendingAction(AgentTable, table=True):
    """An action waiting for the person's tap (B4 confirmations): exactly the tool call
    Claude proposed. Only the newest one in a chat can be confirmed, for 15 minutes; a tap
    moves it out of "waiting" once (so two taps can't run it twice). The arguments may be
    private (amounts, names): /forget deletes the person's rows.

    A confirmed row with no `finished_at` = a tap a restart cut off mid-call (Render gives
    30 s on a deploy): B4 part 2(a)'s startup note finds those too - hence chat_id + lang.
    The columns are final before the first deploy (no migrations)."""

    id: int | None = Field(default=None, primary_key=True)
    telegram_user_id: int = Field(sa_column=Column(BigInteger, index=True, nullable=False))
    chat_id: int = Field(sa_column=Column(BigInteger, index=True, nullable=False))
    lang: str  # the person's language at the time (texts.Lang): for the startup note
    tool: str  # the calls' names, comma-joined (actions.py)
    arguments: Any = Field(sa_column=Column(JSON, nullable=False))  # [{tool, arguments, line}]
    state: str = "waiting"  # waiting -> confirmed | cancelled | replaced
    created_at: datetime = Field(default_factory=utcnow)
    decided_at: datetime | None = None
    # After confirmed calls: done | partial (some refused) | refused (all) | unknown (broke off).
    outcome: str | None = None
    finished_at: datetime | None = None


class EventDraft(AgentTable, table=True):
    """/newevent (B4g): the answers so far, one draft per PERSON in a chat (like Confirm:
    in a group, someone else's text must never answer it), asked step by step by the bot
    itself (no Claude). In the database, so a restart mid-way doesn't lose it; deleted when
    the event is made or cancelled, and ignored when older than DRAFT_MINUTES."""

    chat_id: int = Field(sa_column=Column(BigInteger, primary_key=True, autoincrement=False))
    telegram_user_id: int = Field(
        sa_column=Column(BigInteger, primary_key=True, autoincrement=False)
    )
    # title -> date -> time -> place -> budget -> confirm -> sent (create_event went out;
    # a draft left "sent" was cut off by a restart: the event MAY exist) - hosting/new_event.py
    step: str
    lang: str  # the language the questions are asked in (texts.Lang)
    title: str | None = None
    date: str | None = None  # ISO "2026-12-31"
    time: str | None = None  # "20:00"
    place: str | None = None
    budget: str | None = None  # as typed, digits only, e.g. "1500"
    updated_at: datetime = Field(default_factory=utcnow)


class ReminderSent(AgentTable, table=True):
    """A daily reminder (B9) that was sent - or is being sent: the row is written BEFORE
    the message goes out, so a second run the same day (a retry, two calls) never sends it
    twice; a failed send removes its row, so the next run tries again. `day` is the run's
    day: the host's digest is daily, the others are once per event anyway."""

    kind: str = Field(primary_key=True)  # tomorrow | expenses | settle | digest
    event_id: str = Field(primary_key=True)
    telegram_user_id: int = Field(
        sa_column=Column(BigInteger, primary_key=True, autoincrement=False)
    )
    day: date = Field(primary_key=True)
    sent_at: datetime = Field(default_factory=utcnow)


class ReleaseSent(AgentTable, table=True):
    """A release's patch notes (releases.py) sent to a person - or being sent: written BEFORE
    the send, like ReminderSent, so a restart or two instances never send them twice."""

    version: str = Field(primary_key=True)
    telegram_user_id: int = Field(
        sa_column=Column(BigInteger, primary_key=True, autoincrement=False)
    )
    sent_at: datetime = Field(default_factory=utcnow)


def database_url(url: str) -> str:
    """Neon gives `postgresql://...`, which SQLAlchemy would open with psycopg2 (not
    installed); the bot uses psycopg 3."""
    for prefix in ("postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url.removeprefix(prefix)
    return url


POSTGRES_TIMEOUT_SECONDS = 10  # connecting, and each statement


def connect_args(url: str) -> dict[str, Any]:
    """Driver time limits for Postgres. `anyio.fail_after` around a database call can't
    interrupt the worker thread it runs in (run_in_session), so without these a hanging
    Neon connection would block for minutes - and the reply and the chat's lock with it.
    (`options` needs Neon's DIRECT connection: its pooler refuses startup options.)"""
    if not url.startswith("postgresql"):
        return {}  # SQLite: its own 5 s wait for a locked file
    return {
        "connect_timeout": POSTGRES_TIMEOUT_SECONDS,
        "options": f"-c statement_timeout={POSTGRES_TIMEOUT_SECONDS * 1000}",
    }


def make_engine(url: str) -> Engine:
    """An engine for `url`. A local SQLite file gets its folder created."""
    url = database_url(url)
    if url.startswith("sqlite:///") and url != "sqlite:///:memory:":
        Path(url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    # pool_pre_ping: Neon closes idle connections; check before use instead of failing.
    return create_engine(url, pool_pre_ping=True, connect_args=connect_args(url))


def init_db(engine: Engine) -> None:
    """Create missing tables (never changes existing ones)."""
    AgentTable.metadata.create_all(engine)


async def run_in_session[T](
    engine: Engine, work: Callable[[Session], T], *, abandon_on_cancel: bool = False
) -> T:
    """`work(session)` in one transaction, in a worker thread: database calls block, and a
    slow Neon round trip must not stop the bot from answering others.

    A time limit around this waits for the thread to finish (it can't be interrupted) -
    the driver timeouts (`connect_args`) bound that. abandon_on_cancel=True stops waiting at
    once and lets the thread finish alone: ONLY for writes whose late success is harmless
    (a cost row). Never for sign-up steps: the person would hear "failed" while the
    transaction still commits."""

    def in_thread() -> T:
        with Session(engine, expire_on_commit=False) as session:
            result = work(session)
            session.commit()
            return result

    return await anyio.to_thread.run_sync(in_thread, abandon_on_cancel=abandon_on_cancel)
