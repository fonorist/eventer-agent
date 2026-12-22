"""🎉 New event's steps (hosting/new_event.py) and the grouped Confirm lines - pure parts."""

from datetime import date

import pytest
from pytest_check import check

from eventer_agent.agent.confirm_text import grouped
from eventer_agent.agent.texts import EN, RU
from eventer_agent.hosting import new_event
from eventer_agent.hosting.new_event import Draft

SATURDAY = date(2026, 12, 12)


def _draft(step: str, **answered: str) -> Draft:
    return Draft(chat_id=1, user_id=1, step=step, lang="en", **answered)


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("31.12", date(2026, 12, 31)),
        ("31/12", date(2026, 12, 31)),
        ("31.12.26", date(2026, 12, 31)),
        ("31.12.2026", date(2026, 12, 31)),
        ("2026-12-31", date(2026, 12, 31)),
        ("1.1", date(2027, 1, 1)),  # this year's has passed: next year
        ("31.02", None),
        ("tomorrow", None),
    ],
)
def test_a_typed_date_is_day_first(typed: str, expected: date | None) -> None:
    # Act
    answered = new_event.answer(_draft("date"), typed, SATURDAY)

    # Assert
    if expected is None:
        assert answered == "ev_bad_date"
    else:
        assert isinstance(answered, Draft) and answered.date == expected.isoformat()


def test_a_past_date_is_asked_again() -> None:
    assert new_event.answer(_draft("date"), "1.12.2026", SATURDAY) == "ev_past_date"


@pytest.mark.parametrize(
    ("typed", "expected"),
    [("20", "20:00"), ("8:30", "08:30"), ("20.15", "20:15"), ("24:00", None), ("soon", None)],
)
def test_a_typed_time(typed: str, expected: str | None) -> None:
    answered = new_event.answer(_draft("time"), typed, SATURDAY)

    assert (answered.time if isinstance(answered, Draft) else answered) == (
        expected or "ev_bad_time"
    )


@pytest.mark.parametrize(
    ("typed", "expected"),
    [("1,500", "1500"), ("₪ 2000", "2000"), ("0", None), ("lots", None)],
)
def test_a_typed_budget(typed: str, expected: str | None) -> None:
    answered = new_event.answer(_draft("budget"), typed, SATURDAY)

    assert (answered.budget if isinstance(answered, Draft) else answered) == (
        expected or "ev_bad_budget"
    )


def test_buttons_and_skips_fill_the_steps_in_order() -> None:
    # Arrange - a tap sends the button's text, like typing it
    draft = new_event.start(1, 1, "en")
    answers = ["🎄 New Year party", "31.12", EN.ev_skip, EN.ev_at_home, EN.ev_skip]

    # Act
    for value in answers:
        answered = new_event.answer(draft, value, SATURDAY)
        assert isinstance(answered, Draft)
        draft = answered

    # Assert - the button's emoji isn't part of the title or the place
    assert (draft.step, draft.title, draft.date, draft.time, draft.place, draft.budget) == (
        "confirm",
        "New Year party",
        "2026-12-31",
        None,
        "At my place",
        None,
    )


def test_a_button_of_another_language_still_counts() -> None:
    answered = new_event.answer(_draft("time"), RU.ev_skip, SATURDAY)

    assert isinstance(answered, Draft) and (answered.step, answered.time) == ("place", None)


def test_a_skipped_title_is_the_default() -> None:
    skipped = new_event.answer(_draft("title"), EN.ev_skip, SATURDAY)

    assert isinstance(skipped, Draft) and skipped.title == EN.ev_default_title


def test_the_date_has_no_skip_and_every_step_has_cancel() -> None:
    for step in new_event.STEPS:
        asked = new_event.question(_draft(step, title="X", date="2026-12-31"))
        labels = [label for row in asked.keyboard for label in row]
        with check:
            assert EN.ev_cancel in labels, step
        with check:
            assert (EN.ev_skip in labels) == (step in ("title", "time", "place", "budget")), step


def test_every_typed_step_shows_an_example_in_the_input_field() -> None:
    hints = [new_event.question(_draft(step)).hint for step in new_event.STEPS[:-1]]

    assert all(hint and len(hint) <= 64 for hint in hints)


def test_no_ready_made_dates_times_or_budgets() -> None:
    """George, 2026-12-22: those options were "weird" - typed, with an example."""
    for step in ("date", "time", "budget"):
        asked = new_event.question(_draft(step))
        labels = {label for row in asked.keyboard for label in row}
        with check:
            assert labels <= {EN.ev_skip, EN.ev_cancel}, step


def test_the_time_goes_into_the_notes_in_the_persons_language() -> None:
    # Arrange
    draft = Draft(1, 1, "confirm", "ru", "Новый год", "2026-12-31", "20:30", "У меня", "1500")

    # Act
    args = new_event.create_arguments(draft)

    # Assert
    assert args == {
        "title": "Новый год",
        "date": "2026-12-31",
        "location": "У меня",
        "budget": "1500",
        "notes": RU.ev_starts_at.format(time="20:30"),
    }


def test_the_summary_shows_every_answer() -> None:
    draft = _draft("confirm", title="BBQ", date="2026-12-31", time="20:00", place="Park")

    assert new_event.summary(draft) == "🎉 BBQ\n📅 Thu 31.12.2026\n🕗 20:00\n📍 Park"


# --- grouped Confirm lines (George, 2026-12-22: "Add an expense" once is enough) ----------


def test_lines_of_one_action_share_a_heading() -> None:
    lines = grouped(
        [
            ("➡️", 'Add an expense: amount 20 · "Steaks"'),
            ("➡️", 'Add an expense: amount 80 · "Cheese"'),
            ("➡️", "Record a payment: amount 50 · you paid Dana"),
        ]
    )

    assert lines == [
        "➡️ Add an expense (×2):",
        '• amount 20 · "Steaks"',
        '• amount 80 · "Cheese"',
        "➡️ Record a payment: amount 50 · you paid Dana",
    ]


def test_mixed_outcomes_keep_each_mark() -> None:
    lines = grouped([("✅", "Add an expense: amount 20"), ("❌", "Add an expense: amount 5: no")])

    assert lines == ["Add an expense (×2):", "✅ amount 20", "❌ amount 5: no"]


def test_an_action_without_details_is_never_grouped() -> None:
    lines = grouped([("➡️", "Set up the Secret Santa"), ("➡️", "Set up the Secret Santa")])

    assert lines == ["➡️ Set up the Secret Santa", "➡️ Set up the Secret Santa"]
