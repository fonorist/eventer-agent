"""The bot's database pieces: token encryption, sign-up steps + accounts, history rows."""

import base64
from pathlib import Path
from typing import Any

import pytest
from cryptography.fernet import InvalidToken
from pytest_check import check
from sqlalchemy import Engine, inspect
from sqlmodel import Session, SQLModel, select

from eventer_agent.accounts import DbAccounts, NoSignup, PendingSignup
from eventer_agent.agent.conversation import Account
from eventer_agent.crypto import TokenBox
from eventer_agent.db import EventTrack, Signup, Turn, database_url, init_db, make_engine
from eventer_agent.history_store import DbHistory

pytestmark = pytest.mark.anyio

KEY = base64.urlsafe_b64encode(b"k" * 32).decode()


@pytest.fixture
def engine(tmp_path: Path) -> Engine:
    engine = make_engine(f"sqlite:///{tmp_path / 'db' / 'agent.db'}")
    init_db(engine)
    return engine


@pytest.fixture
def accounts(engine: Engine) -> DbAccounts:
    return DbAccounts(engine, TokenBox(KEY))


def _turn(text: str) -> Any:
    note = {"type": "text", "text": "<context>...</context>"}
    return {"role": "user", "content": [note, {"type": "text", "text": text}]}


async def _signup(accounts: DbAccounts, user_id: int) -> PendingSignup:
    signup = await accounts.signup_of(user_id)
    assert signup is not None
    return signup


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


# --- tables and URLs ---------------------------------------------------------------------


def test_only_the_bots_own_tables_are_created(engine: Engine) -> None:
    """eventer-mcp (installed for the tests) registers its tables in SQLModel's shared
    metadata; they must never appear in the bot's database."""
    # Arrange - eventer-mcp's models are imported in this test process
    import eventer_mcp.models  # noqa: F401

    # Act
    tables = sorted(inspect(engine).get_table_names())

    # Assert
    assert (tables, "user" in SQLModel.metadata.tables) == (
        [
            "answercost",
            "eventdraft",
            "eventplaylist",
            "eventtrack",
            "pendingaction",
            "person",
            "personlang",
            "releasesent",
            "remindersent",
            "signup",
            "spotifylink",
            "turn",
        ],
        True,
    )


def test_init_db_twice_keeps_the_data(engine: Engine) -> None:
    # Act + Assert - a restart runs it again: no error
    init_db(engine)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "postgresql://u:p@ep.neon.tech/db?sslmode=require",
            "postgresql+psycopg://u:p@ep.neon.tech/db?sslmode=require",
        ),
        ("postgres://u:p@host/db", "postgresql+psycopg://u:p@host/db"),
        ("postgresql+psycopg://u:p@host/db", "postgresql+psycopg://u:p@host/db"),
        ("sqlite:///agent.db", "sqlite:///agent.db"),
    ],
    ids=["neon", "short_scheme", "already_explicit", "sqlite"],
)
def test_a_neon_url_uses_psycopg_3(url: str, expected: str) -> None:
    """SQLAlchemy would open a bare postgresql:// URL with psycopg2, which isn't installed."""
    assert database_url(url) == expected


# --- sign-up steps -----------------------------------------------------------------------


async def test_a_sign_up_goes_name_then_eventer_user_then_account(accounts: DbAccounts) -> None:
    # Act
    await accounts.start_signup(7, "X7K2P9AB")
    proposal = await accounts.propose_name(7, "Dana K")
    proposed = await _signup(accounts, 7)
    await accounts.set_eventer_user(
        7, display_name="Dana K", eventer_user_id="usr_1", token="etk_dana"
    )
    named = await _signup(accounts, 7)
    account = await accounts.finish_signup(7)

    # Assert
    with check:
        assert proposed == PendingSignup(
            invite_code="X7K2P9AB", proposed_name="Dana K", proposal=proposal
        )
    with check:  # the eventer user waits with the sign-up (the proposed name is done)
        assert named == PendingSignup(
            invite_code="X7K2P9AB",
            proposal=proposal,
            display_name="Dana K",
            eventer_user_id="usr_1",
            token="etk_dana",
        )
    with check:
        assert (account, await accounts.account_for(7), await accounts.signup_of(7)) == (
            Account(token="etk_dana", display_name="Dana K"),
            Account(token="etk_dana", display_name="Dana K"),
            None,
        )


async def test_the_pending_token_is_stored_encrypted(accounts: DbAccounts, engine: Engine) -> None:
    # Arrange
    await accounts.start_signup(7, "X7K2P9AB")

    # Act
    await accounts.set_eventer_user(
        7, display_name="Dana", eventer_user_id="usr_1", token="etk_dana"
    )

    # Assert
    with Session(engine) as session:
        row = session.exec(select(Signup)).one()
    assert (row.token_encrypted is not None, "etk_dana" in repr(row)) == (True, False)


async def test_every_proposal_gets_a_new_number(accounts: DbAccounts) -> None:
    # Arrange
    await accounts.start_signup(7, None)

    # Act
    first = await accounts.propose_name(7, "Dana")
    second = await accounts.propose_name(7, "Hi there")
    cleared = await accounts.propose_name(7, None)  # "Change"

    # Assert - an older "Yes" button carries an older number
    assert (first < second < cleared, (await _signup(accounts, 7)).proposed_name) == (True, None)


async def test_a_new_link_replaces_the_code_but_keeps_the_eventer_user(
    accounts: DbAccounts,
) -> None:
    # Arrange - named, the first code was refused
    await accounts.start_signup(7, "OLDCODE1")
    await accounts.set_eventer_user(
        7, display_name="Dana", eventer_user_id="usr_1", token="etk_dana"
    )
    await accounts.drop_invite(7)
    dropped = await _signup(accounts, 7)

    # Act
    await accounts.start_signup(7, "NEWCODE2")

    # Assert
    signup = await _signup(accounts, 7)
    assert (dropped.invite_code, signup.invite_code, signup.eventer_user_id) == (
        None,
        "NEWCODE2",
        "usr_1",
    )


async def test_steps_for_someone_not_signing_up_are_refused(accounts: DbAccounts) -> None:
    with check, pytest.raises(NoSignup):
        await accounts.propose_name(404, "Dana")
    with check, pytest.raises(NoSignup):
        await accounts.set_eventer_user(404, display_name="D", eventer_user_id="u", token="t")
    with check, pytest.raises(NoSignup):
        await accounts.finish_signup(404)
    with check:  # nothing to drop: no error
        await accounts.drop_invite(404)


async def test_a_sign_up_without_an_eventer_user_cant_finish(accounts: DbAccounts) -> None:
    # Arrange
    await accounts.start_signup(7, None)

    # Act + Assert
    with pytest.raises(NoSignup):
        await accounts.finish_signup(7)


async def test_forget_removes_the_account_and_the_sign_up(accounts: DbAccounts) -> None:
    # Arrange
    await accounts.start_signup(7, None)
    await accounts.set_eventer_user(
        7, display_name="Dana", eventer_user_id="usr_1", token="etk_dana"
    )
    await accounts.finish_signup(7)
    await accounts.start_signup(8, None)

    # Act
    await accounts.forget(7)
    await accounts.forget(8)
    await accounts.forget(404)  # unknown: no error

    # Assert
    assert (await accounts.account_for(7), await accounts.signup_of(8)) == (None, None)


async def test_forget_clears_who_added_their_songs(engine: Engine, accounts: DbAccounts) -> None:
    """Review: the Telegram id is personal - /forget must not leave it in the song notes."""
    # Arrange - Dana (7) and Max (8) each added a song
    with Session(engine) as session:
        session.add(EventTrack(event_id="evt_1", track_id="t1", label="A – B", added_by=7))
        session.add(EventTrack(event_id="evt_1", track_id="t2", label="C – D", added_by=8))
        session.commit()

    # Act
    await accounts.forget(7)

    # Assert - her song stays (the host can still remove it), but no longer says whose
    with Session(engine) as session:
        rows = session.exec(select(EventTrack).order_by(EventTrack.track_id)).all()
    assert [(row.track_id, row.added_by) for row in rows] == [("t1", None), ("t2", 8)]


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


async def test_reset_hides_the_chat_from_claude_but_keeps_the_rows(engine: Engine) -> None:
    """The rows are eval material until Jan 31; /reset only starts Claude over."""
    # Arrange
    history = DbHistory(engine)
    await history.add(1, 7, _turn("before"), "a")

    # Act
    await history.forget_chat(1)
    await history.add(1, 7, _turn("after"), "b")

    # Assert
    with Session(engine) as session:
        rows = len(session.exec(select(Turn)).all())
    assert (await history.messages(1), rows) == (
        [_turn("after"), {"role": "assistant", "content": "b"}],
        2,
    )


async def test_forget_person_deletes_only_their_turns(engine: Engine) -> None:
    # Arrange
    history = DbHistory(engine)
    await history.add(1, 7, _turn("dana in chat 1"), "a")
    await history.add(1, 8, _turn("alex in chat 1"), "b")
    await history.add(2, 7, _turn("dana in chat 2"), "c")

    # Act
    await history.forget_person(7)

    # Assert
    assert (await history.messages(1), await history.messages(2)) == (
        [_turn("alex in chat 1"), {"role": "assistant", "content": "b"}],
        [],
    )


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "postgresql+psycopg://bot:pw@neon.example/agent",
            {"connect_timeout": 10, "options": "-c statement_timeout=10000"},
        ),
        ("sqlite:////tmp/agent.db", {}),
    ],
    ids=["postgres", "sqlite"],
)
def test_postgres_calls_have_driver_time_limits(url: str, expected: dict[str, object]) -> None:
    """A time limit can't interrupt a database call in its worker thread; these can."""
    from eventer_agent.db import connect_args

    assert connect_args(url) == expected
