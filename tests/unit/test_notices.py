"""Who else to tell after a confirmed action (notices.py), from the server's own results."""

import json

from eventer_agent.notices import Tell, santa_tells, who_to_tell

PAYMENT = json.dumps(
    {
        "payment": {
            "id": "pay_1",
            "from_user_id": "usr_dana",
            "from_name": "Dana",
            "to_user_id": "usr_george",
            "to_name": "George",
            "amount": "₪50.00",
        }
    }
)
EXPENSE = json.dumps(
    {
        "expense": {
            "id": "exp_1",
            "description": "Wine\nand more",
            "amount": "₪90.00",
            "paid_by": "George",
            "shares": [
                {"user_id": "usr_george", "name": "George", "amount": "₪45.00"},
                {"user_id": "usr_dana", "name": "Dana", "amount": "₪45.00"},
            ],
        }
    }
)


def test_a_payment_tells_both_sides_from_their_side() -> None:
    # Act + Assert - the tapper is dropped later (front.py), not here
    assert who_to_tell("record_payment", PAYMENT) == [
        Tell("usr_george", "notice_paid_you", {"who": "Dana", "amount": "₪50.00"}),
        Tell("usr_dana", "notice_you_paid", {"who": "George", "amount": "₪50.00"}),
    ]


def test_an_expense_tells_everyone_with_a_share_their_share() -> None:
    # Act
    tells = who_to_tell("add_expense", EXPENSE)

    # Assert - one line, even if the description had a line break
    assert tells == [
        Tell(
            user,
            "notice_share",
            {"who": "George", "what": "Wine and more", "amount": "₪90.00", "share": "₪45.00"},
        )
        for user in ("usr_george", "usr_dana")
    ]


def test_a_changed_expense_says_changed() -> None:
    assert {t.key for t in who_to_tell("update_expense", EXPENSE)} == {"notice_share_changed"}


def test_other_tools_and_odd_results_tell_nobody() -> None:
    # Act + Assert
    assert (
        who_to_tell("add_item", EXPENSE),
        who_to_tell("add_expense", "Error: no such event"),
        who_to_tell("record_payment", "[]"),
    ) == ([], [], [])


def test_after_a_draw_every_guest_is_told_and_nothing_about_targets() -> None:
    # Arrange
    guests = json.dumps({"guests": [{"user_id": "usr_a"}, {"user_id": "usr_b"}, {"x": 1}]})

    # Act + Assert
    assert santa_tells(guests) == [
        Tell("usr_a", "notice_santa", {}),
        Tell("usr_b", "notice_santa", {}),
    ]
