"""The daily message limit and the cost rows (usage.py), on a real (temp) database."""

from datetime import date

import pytest
from anthropic.types import CacheCreation, Usage
from pytest_check import check
from sqlalchemy import Engine
from sqlmodel import Session, select

from eventer_agent.db import AnswerCost
from eventer_agent.usage import FORGOTTEN, DbUsage, cache_writes

pytestmark = pytest.mark.anyio

DAY = date(2026, 12, 20)
NEXT_DAY = date(2026, 12, 21)
DANA, MAYA = 2, 3


def _rows(engine: Engine) -> list[AnswerCost]:
    with Session(engine) as session:
        return list(session.exec(select(AnswerCost).order_by(AnswerCost.id)))  # type: ignore[arg-type]


async def _take(usage: DbUsage, user_id: int = DANA, day: date = DAY, limit: int | None = 3):
    return await usage.take(user_id=user_id, chat_id=user_id, lang="he", day=day, limit=limit)


async def test_messages_are_counted_until_the_limit(agent_db: Engine) -> None:
    # Arrange
    usage = DbUsage(agent_db, model="claude-test")

    # Act - limit 3: the fourth is refused and writes nothing
    taken = [await _take(usage) for _ in range(4)]

    # Assert
    with check:
        assert [row is not None for row in taken] == [True, True, True, False]
    with check:
        assert len(_rows(agent_db)) == 3


async def test_the_limit_is_per_person_and_per_day(agent_db: Engine) -> None:
    # Arrange - Dana used up her day
    usage = DbUsage(agent_db, model="claude-test")
    for _ in range(3):
        await _take(usage)

    # Act
    maya = await _take(usage, user_id=MAYA)
    dana_tomorrow = await _take(usage, day=NEXT_DAY)

    # Assert
    assert (maya is not None, dana_tomorrow is not None) == (True, True)


async def test_without_a_limit_everything_is_still_counted(agent_db: Engine) -> None:
    """The owner: no limit, but the party's cost still includes their messages."""
    # Arrange
    usage = DbUsage(agent_db, model="claude-test")

    # Act
    taken = [await _take(usage, limit=None) for _ in range(5)]

    # Assert
    assert (None not in taken, len(_rows(agent_db))) == (True, 5)


async def test_an_answers_tokens_are_added_up(agent_db: Engine) -> None:
    # Arrange - two Claude calls; the API leaves the cache fields out when nothing was cached
    usage = DbUsage(agent_db, model="claude-test")
    row = await _take(usage)
    assert row is not None
    calls = [
        Usage(input_tokens=100, output_tokens=20, cache_read_input_tokens=800),
        Usage(
            input_tokens=50,
            output_tokens=40,
            cache_creation_input_tokens=300,
            cache_creation=CacheCreation(
                ephemeral_5m_input_tokens=100, ephemeral_1h_input_tokens=200
            ),
        ),
    ]
    [started] = _rows(agent_db)

    # Act
    await usage.record(row, calls)

    # Assert - the sums, the two cache lifetimes apart, and finished
    [saved] = _rows(agent_db)
    with check:
        assert (
            saved.claude_calls,
            saved.input_tokens,
            saved.cache_read_tokens,
            saved.cache_write_5m_tokens,
            saved.cache_write_1h_tokens,
            saved.output_tokens,
        ) == (2, 150, 800, 100, 200, 60)
    with check:
        assert (started.finished_at, saved.finished_at is not None) == (None, True)
    with check:
        assert (saved.model, saved.lang) == ("claude-test", "he")


async def test_forget_keeps_the_cost_but_not_whose_it_was(agent_db: Engine) -> None:
    # Arrange
    usage = DbUsage(agent_db, model="claude-test")
    await _take(usage)
    await _take(usage, user_id=MAYA)

    # Act
    await usage.forget(DANA)

    # Assert - both rows stay; Dana's no longer says who or which chat
    assert [(row.telegram_user_id, row.chat_id) for row in _rows(agent_db)] == [
        (FORGOTTEN, FORGOTTEN),
        (MAYA, MAYA),
    ]


async def test_an_answer_that_never_reached_claude_gives_its_place_back(agent_db: Engine) -> None:
    """A Claude outage (or a planner that's down) cost nothing: it mustn't use up the day."""
    # Arrange - limit 1, used by an answer that failed before any Claude call
    usage = DbUsage(agent_db, model="claude-test")
    row = await _take(usage, limit=1)
    assert row is not None

    # Act
    await usage.record(row, [])
    again = await _take(usage, limit=1)

    # Assert
    assert (again is not None, len(_rows(agent_db))) == (True, 1)


def test_cache_writes_without_the_split_count_as_five_minutes() -> None:
    assert cache_writes(Usage(input_tokens=1, output_tokens=1, cache_creation_input_tokens=70)) == (
        70,
        0,
    )


def test_the_limit_query_has_its_own_index(agent_db: Engine) -> None:
    """One (person, day) index: exactly what every message's count looks up."""
    from sqlalchemy import inspect

    indexes = {tuple(i["column_names"]) for i in inspect(agent_db).get_indexes("answercost")}
    assert ("telegram_user_id", "day") in indexes


def test_a_waiting_action_stored_before_batches_reads_as_one_call() -> None:
    """Rows written before one button could hold several calls kept a single call's
    arguments as a dict; they still read (no migration)."""
    from eventer_agent.actions import TakenCall, _calls_of  # pyright: ignore[reportPrivateUsage]

    # Act + Assert
    assert _calls_of("add_expense", {"amount": 5}) == (
        TakenCall("add_expense", {"amount": 5}, "add_expense"),
    )
