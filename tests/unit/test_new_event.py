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


def test_the_date_buttons_are_the_useful_days_each_once() -> None:
    # Act - a Saturday: "Sat" would be today again
    choices = new_event.date_choices(SATURDAY, "en")

    # Assert
    assert [label for label, _ in choices] == [
        "Today · 12.12",
        "Tomorrow · 13.12",
        "Fri · 18.12",
        "31.12",
    ]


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
    answered = new_event.answer(_draft("date"), typed, SATURDAY, tapped=False)

    # Assert
    if expected is None:
        assert answered == "ev_bad_date"
    else:
        assert isinstance(answered, Draft) and answered.date == expected.isoformat()


def test_a_past_date_is_asked_again() -> None:
    assert new_event.answer(_draft("date"), "1.12.2026", SATURDAY, tapped=False) == "ev_past_date"


@pytest.mark.parametrize(
    ("typed", "expected"),
    [("20", "20:00"), ("8:30", "08:30"), ("20.15", "20:15"), ("24:00", None), ("soon", None)],
)
def test_a_typed_time(typed: str, expected: str | None) -> None:
    answered = new_event.answer(_draft("time"), typed, SATURDAY, tapped=False)

    assert (answered.time if isinstance(answered, Draft) else answered) == (
        expected or "ev_bad_time"
    )


@pytest.mark.parametrize(
    ("typed", "expected"),
    [("1,500", "1500"), ("₪ 2000", "2000"), ("0", None), ("lots", None)],
)
def test_a_typed_budget(typed: str, expected: str | None) -> None:
    answered = new_event.answer(_draft("budget"), typed, SATURDAY, tapped=False)

    assert (answered.budget if isinstance(answered, Draft) else answered) == (
        expected or "ev_bad_budget"
    )


def test_buttons_and_skips_fill_the_steps_in_order() -> None:
    # Arrange
    draft = new_event.start(1, 1, "en")
    steps: list[tuple[str, bool]] = [
        ("0", True),  # 🎄 New Year party
        ("2026-12-31", True),
        (new_event.SKIP, True),  # no time
        (new_event.HOME, True),
        (new_event.SKIP, True),  # no budget
    ]

    # Act
    for value, tapped in steps:
        answered = new_event.answer(draft, value, SATURDAY, tapped=tapped)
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


def test_a_skipped_title_is_the_default_and_a_typed_skip_word_is_a_title() -> None:
    skipped = new_event.answer(_draft("title"), new_event.SKIP, SATURDAY, tapped=True)
    typed = new_event.answer(_draft("title"), "-", SATURDAY, tapped=False)

    with check:
        assert isinstance(skipped, Draft) and skipped.title == EN.ev_default_title
    with check:
        assert isinstance(typed, Draft) and typed.title == "-"


def test_the_date_has_no_skip_button() -> None:
    asked = new_event.question(_draft("date"), SATURDAY)

    labels = [label for row in asked.choices for label, _ in row]
    assert EN.ev_skip not in labels and EN.ev_cancel in labels


def test_every_button_says_its_step() -> None:
    for step in new_event.STEPS:
        asked = new_event.question(_draft(step, title="X", date="2026-12-31"), SATURDAY)
        datas = [data for row in asked.choices for _, data in row]
        with check:
            assert datas and all(data.startswith(f"ev:{step}:") for data in datas), step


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
