"""B9's own clock (`reminders.run_daily`): the day's reminders from 10:00 Israel time, once
more 5 minutes later, and as soon as the bot is up after a late wake-up - no outside cron
job needed (George, 2026-12-23)."""

from datetime import date, datetime, timedelta
from typing import Any

import pytest

from eventer_agent.reminders import run_daily

pytestmark = pytest.mark.anyio


class Stop(Exception):
    pass


class FakeReminders:
    def __init__(self, fail: bool = False) -> None:
        self.days: list[date] = []
        self.at: list[str] = []  # the clock's time at each run, "HH:MM"
        self.clock: datetime | None = None  # the last reading (set by _clock)
        self.fail = fail

    async def run(self, today: date, send: Any) -> None:
        self.days.append(today)
        assert self.clock is not None
        self.at.append(self.clock.strftime("%H:%M"))
        if self.fail:
            raise RuntimeError("eventer-mcp down")


async def _clock(moments: list[datetime], reminders: FakeReminders, also: Any = None) -> None:
    """run_daily over these clock readings (one per loop), then stopped."""
    readings = iter(moments)

    def now() -> datetime:
        try:
            reminders.clock = next(readings)
        except StopIteration:
            raise Stop from None
        return reminders.clock

    async def sleep(seconds: float) -> None:
        pass

    with pytest.raises(Stop):
        await run_daily(reminders, lambda *_: None, now=now, sleep=sleep, also=also)  # type: ignore[arg-type]


def _minutes(start: datetime, *offsets: int) -> list[datetime]:
    return [start + timedelta(minutes=m) for m in offsets]


async def test_the_days_two_runs_start_at_ten_and_five_minutes_later() -> None:
    # Arrange - the clock from 09:58 to 10:12, a reading a minute
    reminders = FakeReminders()
    nine_58 = datetime(2026, 12, 30, 9, 58)

    # Act
    await _clock(_minutes(nine_58, *range(15)), reminders)

    # Assert - at 10:00 and 10:05; nothing before, nothing more
    assert (reminders.days, reminders.at) == ([date(2026, 12, 30)] * 2, ["10:00", "10:05"])


async def test_a_bot_up_late_runs_them_at_once() -> None:
    """Asleep (or down) at 10:00: the first look at the clock after the wake-up runs them."""
    reminders = FakeReminders()

    await _clock([datetime(2026, 12, 30, 13, 17)], reminders)

    assert reminders.days == [date(2026, 12, 30)]


async def test_the_next_day_runs_again() -> None:
    reminders = FakeReminders()
    day1 = _minutes(datetime(2026, 12, 30, 10, 0), 0, 5, 60)
    day2 = _minutes(datetime(2026, 12, 31, 10, 0), 0, 5)

    await _clock([*day1, *day2], reminders)

    assert reminders.days == [date(2026, 12, 30)] * 2 + [date(2026, 12, 31)] * 2


async def test_a_failed_run_never_stops_the_clock() -> None:
    reminders = FakeReminders(fail=True)

    await _clock(_minutes(datetime(2026, 12, 30, 10, 0), 0, 5), reminders)

    assert len(reminders.days) == 2


async def test_nothing_before_ten_or_from_nine_in_the_evening() -> None:
    """Review: a guest's message waking the bot at 23:40 must not bring a "⏰ Tomorrow"."""
    reminders = FakeReminders()

    await _clock(
        [
            datetime(2026, 12, 30, 9, 59),
            datetime(2026, 12, 30, 21, 0),
            datetime(2026, 12, 30, 23, 40),
        ],
        reminders,
    )

    assert reminders.days == []


async def test_the_patch_notes_run_first_on_the_same_clock() -> None:
    order: list[str] = []

    class Notes:
        async def run(self, send: Any) -> None:
            order.append("notes")

    class Reminders(FakeReminders):
        async def run(self, today: date, send: Any) -> None:
            order.append("reminders")

    await _clock([datetime(2026, 12, 30, 14, 0)], Reminders(), also=Notes())

    assert order == ["notes", "reminders"]
