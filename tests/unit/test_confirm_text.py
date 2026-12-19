"""The bot's own line under a Confirm button (agent/confirm_text.py)."""

import pytest

from eventer_agent.agent.confirm_text import MAX_TEXT, confirm_line
from eventer_agent.agent.loop import Proposal, ProposedCall
from eventer_agent.agent.texts import EN

NAMES = {"usr_dana": "Dana", "usr_alex": "Alex", "itm_wine": "Red wine", "exp_meat": "Meat"}
UNKNOWN = "\n⚠️ I couldn't check which one - read the message above carefully"


@pytest.mark.parametrize(
    ("tool", "arguments", "lang", "line"),
    [
        (  # the stored amount, never Claude's: 3400 shows as 3400; who shares, by name
            "add_expense",
            {
                "event_id": "evt_a",
                "amount": 3400,
                "description": "Wine",
                "contains": ["alcohol"],
                "split_among": ["usr_dana", "usr_alex"],
            },
            "en",
            '➡️ Add an expense: amount 3400 · "Wine" · contains alcohol · split among Dana, Alex',
        ),
        (
            "remove_guest",
            {"event_id": "evt_a", "user_id": "usr_dana"},
            "en",
            "➡️ Remove a guest: Dana",
        ),
        ("delete_item", {"item_id": "itm_wine"}, "en", '➡️ Delete an item: "Red wine"'),
        ("delete_expense", {"expense_id": "exp_meat"}, "en", '➡️ Delete an expense: "Meat"'),
        (
            "record_payment",
            {"event_id": "evt_a", "amount": "60", "to_user": "usr_dana"},
            "en",
            "➡️ Record a payment: amount 60 · you paid Dana",
        ),
        (
            "update_event",
            {"event_id": "evt_a", "currency": "USD"},
            "en",
            "➡️ Change the event: currency USD",
        ),
        (
            "set_santa_participation",
            {"event_id": "evt_a", "take_part": False},
            "en",
            "➡️ Change Secret Santa participation: opting out",
        ),
        (
            "add_expense",
            {"event_id": "evt_a", "amount": 340, "description": "יין", "contains": ["alcohol"]},
            "he",
            '➡️ הוספת הוצאה: סכום 340 · "יין" · מכיל אלכוהול',
        ),
        (
            "add_expense",
            {"event_id": "evt_a", "amount": 340, "exclude": ["usr_alex"]},
            "ru",
            "➡️ Добавить расход: сумма 340 · кроме: Alex",
        ),
    ],
    ids=[
        "money_split",
        "remove_guest",
        "delete_item",
        "delete_expense",
        "payment_sent",
        "currency",
        "santa_out",
        "hebrew",
        "russian",
    ],
)
def test_the_line_shows_the_stored_call_by_name(
    tool: str, arguments: dict[str, object], lang: str, line: str
) -> None:
    assert confirm_line(Proposal((ProposedCall(tool, arguments),), NAMES), lang) == line  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("tool", "arguments", "line"),
    [
        ("remove_guest", {"event_id": "evt_a", "user_id": "usr_x"}, "➡️ Remove a guest"),
        ("delete_item", {"item_id": "itm_x"}, "➡️ Delete an item"),
        (
            "add_expense",
            {"event_id": "evt_a", "amount": 50, "split_among": ["usr_dana", "usr_x"]},
            "➡️ Add an expense: amount 50 · split among 2 people",
        ),
        (
            "record_payment",
            {"event_id": "evt_a", "amount": 60, "from_user": "usr_x"},
            "➡️ Record a payment: amount 60 · ? paid you",
        ),
    ],
    ids=["guest", "item", "split", "payment"],
)
def test_an_id_without_a_name_says_so(tool: str, arguments: dict[str, object], line: str) -> None:
    """Never a silent "Remove a guest": a warning to read Claude's words carefully."""
    assert confirm_line(Proposal((ProposedCall(tool, arguments),), NAMES), "en") == line + UNKNOWN


def test_ids_never_show_and_long_text_is_cut() -> None:
    line = confirm_line(
        Proposal(
            (ProposedCall("update_item", {"item_id": "itm_secret1", "name": "x" * 200}),),
            {"itm_secret1": "Wine"},
        ),
        "en",
    )
    assert ("itm_secret1" in line, f'"{"x" * MAX_TEXT}…"' in line, '"Wine"' in line) == (
        False,
        True,
        True,
    )


def test_every_language_has_every_label() -> None:
    from eventer_agent.agent.confirm_text import LABELS

    assert {lang: set(labels) for lang, labels in LABELS.items()} == {
        lang: set(LABELS["en"]) for lang in LABELS
    } and EN is not None


def test_several_actions_get_a_line_each_and_one_warning() -> None:
    # Arrange - two expenses, the second for an unknown guest
    proposal = Proposal(
        (
            ProposedCall(
                "add_expense", {"event_id": "evt_a", "amount": 20, "description": "Steaks"}
            ),
            ProposedCall("record_payment", {"event_id": "evt_a", "amount": 5, "to_user": "usr_x"}),
        ),
        NAMES,
    )

    # Act
    block = confirm_line(proposal, "en")

    # Assert
    assert block == (
        '➡️ Add an expense: amount 20 · "Steaks"\n'
        "➡️ Record a payment: amount 5 · you paid ?" + UNKNOWN
    )
