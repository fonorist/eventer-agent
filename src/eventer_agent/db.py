"""The bot's own database: who has an account, chat history, and sign-ups in progress.

Locally a SQLite file (~/.eventer-agent/agent.db); in production Neon Postgres. Tables
are created at startup (`init_db`). There are no migrations: the bot runs for one party,
and a new table (B4's usage rows) is simply created next to the old ones. A change to an
EXISTING table needs a migration or a fresh database - decide then.

What's in here is private (names, messages, encrypted tokens): never log row contents.
"""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import JSON, BigInteger, Column, Engine
from sqlalchemy.orm import registry
from sqlmodel import Field, SQLModel, create_engine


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
    """Someone who opened the bot (with or without an invite) and still has to give the
    name the others will see. Kept in the database, not in memory: a free Render service
    sleeps and restarts, and the person may answer an hour later."""

    telegram_user_id: int = Field(
        sa_column=Column(BigInteger, primary_key=True, autoincrement=False)
    )
    invite_code: str | None = None  # None: the owner, signing up to create an event
    # A typed name waiting for "Yes" (the name is set once, so a typed one is confirmed
    # first: "hi" must not become someone's name by accident).
    proposed_name: str | None = None
    created_at: datetime = Field(default_factory=utcnow)


class Message(AgentTable, table=True):
    """One side of a chat turn, exactly as Claude got it (history.py). Kept until Jan 31
    for history and eval material; /forget deletes a person's rows."""

    id: int | None = Field(default=None, primary_key=True)
    chat_id: int = Field(sa_column=Column(BigInteger, index=True, nullable=False))
    # The person whose turn this is (for the bot's answer: the person it answered), so
    # /forget can find every row about them.
    telegram_user_id: int = Field(sa_column=Column(BigInteger, index=True, nullable=False))
    role: str  # "user" | "assistant"
    content: Any = Field(sa_column=Column(JSON, nullable=False))
    created_at: datetime = Field(default_factory=utcnow)


def make_engine(url: str) -> Engine:
    """An engine for `url`. A local SQLite file gets its folder created."""
    if url.startswith("sqlite:///") and url != "sqlite:///:memory:":
        Path(url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    # pool_pre_ping: Neon closes idle connections; check before use instead of failing.
    return create_engine(url, pool_pre_ping=True)


def init_db(engine: Engine) -> None:
    """Create missing tables (never changes existing ones)."""
    AgentTable.metadata.create_all(engine)
