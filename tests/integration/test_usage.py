"""The daily message limit and the cost rows (usage.py), on a real (temp) database."""

from datetime import date

import pytest
from anthropic.types import Usage
from pytest_check import check
from sqlalchemy import Engine
from sqlmodel import Session, select

from eventer_agent.db import AnswerCost
from eventer_agent.usage import FORGOTTEN, DbUsage

pytestmark = pytest.mark.anyio

DAY = date(2026, 12, 20)
NEXT_DAY = date(2026, 12, 21)
DANA, MAYA = 2, 3


def _rows(engine: Engine) -> list[AnswerCost]:
    with Session(engine) as session:
        return list(session.exec(select(AnswerCost).order_by(AnswerCost.id)))  # type: ignore[arg-type]


async def _take(usage: DbUsage, user_id: int = DANA, day: date = DAY, limit: int | None = 3):
    return await usage.take(user_id=user_id, chat_id=user_id, day=day, limit=limit)


async def test_messages_are_counted_until_the_limit(agent_db: Engine) -> None:
    # Arrange
    usage = DbUsage(agent_db)

    # Act - limit 3: the fourth is refused and writes nothing
    taken = [await _take(usage) for _ in range(4)]

    # Assert
    with check:
        assert [row is not None for row in taken] == [True, True, True, False]
    with check:
        assert len(_rows(agent_db)) == 3


async def test_the_limit_is_per_person_and_per_day(agent_db: Engine) -> None:
    # Arrange - Dana used up her day
    usage = DbUsage(agent_db)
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
    usage = DbUsage(agent_db)

    # Act
    taken = [await _take(usage, limit=None) for _ in range(5)]

    # Assert
    assert (None not in taken, len(_rows(agent_db))) == (True, 5)


async def test_an_answers_tokens_are_added_up(agent_db: Engine) -> None:
    # Arrange - two Claude calls; the API leaves the cache fields out when nothing was cached
    usage = DbUsage(agent_db)
    row = await _take(usage)
    assert row is not None
    calls = [
        Usage(input_tokens=100, output_tokens=20, cache_read_input_tokens=800),
        Usage(input_tokens=50, output_tokens=40, cache_creation_input_tokens=300),
    ]

    # Act
    await usage.record(row, calls)

    # Assert
    [saved] = _rows(agent_db)
    assert (
        saved.claude_calls,
        saved.input_tokens,
        saved.cache_read_tokens,
        saved.cache_write_tokens,
        saved.output_tokens,
    ) == (2, 150, 800, 300, 60)


async def test_forget_keeps_the_cost_but_not_whose_it_was(agent_db: Engine) -> None:
    # Arrange
    usage = DbUsage(agent_db)
    await _take(usage)
    await _take(usage, user_id=MAYA)

    # Act
    await usage.forget(DANA)

    # Assert - both rows stay; Dana's no longer says who or which chat
    assert [(row.telegram_user_id, row.chat_id) for row in _rows(agent_db)] == [
        (FORGOTTEN, FORGOTTEN),
        (MAYA, MAYA),
    ]
