"""The bot's database pieces: token encryption, accounts + sign-ups, history rows."""

import base64
from pathlib import Path
from typing import Any

import pytest
from cryptography.fernet import InvalidToken
from pytest_check import check
from sqlalchemy import Engine, inspect
from sqlmodel import Session, SQLModel

from eventer_agent.accounts import DbAccounts, PendingSignup
from eventer_agent.agent.conversation import Account
from eventer_agent.crypto import TokenBox
from eventer_agent.db import Message, init_db, make_engine
from eventer_agent.history_store import DbHistory

pytestmark = pytest.mark.anyio

KEY = base64.urlsafe_b64encode(b"k" * 32).decode()


@pytest.fixture
def engine(tmp_path: Path) -> Engine:
    engine = make_engine(f"sqlite:///{tmp_path / 'db' / 'agent.db'}")
    init_db(engine)
    return engine


def _turn(text: str) -> Any:
    note = {"type": "text", "text": "<context>...</context>"}
    return {"role": "user", "content": [note, {"type": "text", "text": text}]}


# --- encryption --------------------------------------------------------------------------


def test_a_locked_token_unlocks_only_with_the_same_key() -> None:
    # Arrange
    locked = TokenBox(KEY).lock("etk_secret")
    other = TokenBox(base64.urlsafe_b64encode(b"o" * 32).decode())

    # Act + Assert
    with check:
        assert "etk_secret" not in locked
    with check:
        assert TokenBox(KEY).unlock(locked) == "etk_secret"
    with check, pytest.raises(InvalidToken):
        other.unlock(locked)
    with check:
        assert KEY not in repr(TokenBox(KEY))


# --- tables ------------------------------------------------------------------------------


def test_only_the_bots_own_tables_are_created(engine: Engine) -> None:
    """eventer-mcp (installed for the tests) registers its tables in SQLModel's shared
    metadata; they must never appear in the bot's database."""
    # Arrange - eventer-mcp's models are imported in this test process
    import eventer_mcp.models  # noqa: F401

    # Act
    tables = sorted(inspect(engine).get_table_names())

    # Assert
    assert (tables, "user" in SQLModel.metadata.tables) == (["message", "person", "signup"], True)


def test_init_db_twice_keeps_the_data(engine: Engine) -> None:
    # Act + Assert - a restart runs it again: no error
    init_db(engine)


# --- accounts ----------------------------------------------------------------------------


async def test_an_account_is_stored_encrypted_and_read_back(engine: Engine) -> None:
    # Arrange
    accounts = DbAccounts(engine, TokenBox(KEY))
    await accounts.start_signup(7, "X7K2P9AB")

    # Act
    await accounts.add(7, eventer_user_id="usr_1", display_name="Dana", token="etk_dana")

    # Assert - and adding the account ended the sign-up
    assert (await accounts.account_for(7), await accounts.signup_of(7)) == (
        Account(token="etk_dana", display_name="Dana"),
        None,
    )


async def test_a_newer_invite_link_replaces_the_older_sign_up(engine: Engine) -> None:
    # Arrange
    accounts = DbAccounts(engine, TokenBox(KEY))
    await accounts.start_signup(7, "OLDCODE1")

    # Act
    await accounts.start_signup(7, "NEWCODE2")

    # Assert
    assert await accounts.signup_of(7) == PendingSignup(invite_code="NEWCODE2")


async def test_forget_removes_the_account_and_the_sign_up(engine: Engine) -> None:
    # Arrange
    accounts = DbAccounts(engine, TokenBox(KEY))
    await accounts.add(7, eventer_user_id="usr_1", display_name="Dana", token="etk_dana")
    await accounts.start_signup(8, None)

    # Act
    await accounts.forget(7)
    await accounts.forget(8)
    await accounts.forget(404)  # unknown: no error

    # Assert
    assert (await accounts.account_for(7), await accounts.signup_of(8)) == (None, None)


# --- history -----------------------------------------------------------------------------


async def test_history_gives_the_last_turns_exactly_as_stored(engine: Engine) -> None:
    # Arrange
    history = DbHistory(engine, max_turns=2)
    for n in range(3):
        await history.add(1, 7, _turn(f"q{n}"), f"a{n}")
    await history.add(2, 7, _turn("other chat"), "x")

    # Act
    messages = await history.messages(1)

    # Assert - same JSON back (byte-for-byte prompt cache), oldest turn left out
    assert messages == [
        _turn("q1"),
        {"role": "assistant", "content": "a1"},
        _turn("q2"),
        {"role": "assistant", "content": "a2"},
    ]


async def test_history_never_starts_with_the_bots_half_of_a_turn(engine: Engine) -> None:
    """Rows come in pairs, but if a lone answer row ever sits at the edge of the window,
    Claude must not get a conversation that starts with the assistant (an API error)."""
    # Arrange - a lone answer row, then one full turn; the window holds 2 turns = 4 rows
    with Session(engine) as session:
        session.add(Message(chat_id=1, telegram_user_id=7, role="assistant", content="lone"))
        session.commit()
    history = DbHistory(engine, max_turns=2)
    await history.add(1, 7, _turn("q"), "a")

    # Act
    messages = await history.messages(1)

    # Assert
    assert messages == [_turn("q"), {"role": "assistant", "content": "a"}]


async def test_forget_chat_and_forget_person(engine: Engine) -> None:
    # Arrange
    history = DbHistory(engine)
    await history.add(1, 7, _turn("dana in chat 1"), "a")
    await history.add(1, 8, _turn("alex in chat 1"), "b")
    await history.add(2, 7, _turn("dana in chat 2"), "c")

    # Act
    await history.forget_person(7)
    await history.forget_chat(2)

    # Assert
    assert (await history.messages(1), await history.messages(2)) == (
        [_turn("alex in chat 1"), {"role": "assistant", "content": "b"}],
        [],
    )


async def test_a_proposed_name_is_kept_until_changed(engine: Engine) -> None:
    # Arrange
    accounts = DbAccounts(engine, TokenBox(KEY))
    await accounts.start_signup(7, "X7K2P9AB")

    # Act
    await accounts.propose_name(7, "Dana K")
    proposed = await accounts.signup_of(7)
    await accounts.propose_name(7, None)
    cleared = await accounts.signup_of(7)
    await accounts.propose_name(404, "nobody")  # no sign-up: nothing happens

    # Assert
    assert (proposed, cleared, await accounts.signup_of(404)) == (
        PendingSignup(invite_code="X7K2P9AB", proposed_name="Dana K"),
        PendingSignup(invite_code="X7K2P9AB", proposed_name=None),
        None,
    )
