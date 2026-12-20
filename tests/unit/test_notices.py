"""Who else to tell after a confirmed action (notices.py), from the server's own results."""

import json

import pytest

from eventer_agent.agent.texts import TEXTS
from eventer_agent.notices import NOTICE_KEYS, Tell, host_tells, santa_tells, who_to_tell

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
    # Act + Assert - `who` is the tapper (Dana recorded paying George); the tapper
    # herself is dropped later (front.py), not here
    assert who_to_tell("record_payment", PAYMENT, tapper="Dana") == [
        Tell("usr_george", "notice_paid_you", {"who": "Dana", "amount": "₪50.00"}),
        Tell("usr_dana", "notice_you_paid", {"who": "Dana", "amount": "₪50.00"}),
    ]


def test_an_expense_tells_everyone_with_a_share_their_share() -> None:
    # Act
    tells = who_to_tell("add_expense", EXPENSE, tapper="George")

    # Assert - one line, even if the description had a line break
    assert tells == [
        Tell(
            user,
            "notice_share",
            {"who": "George", "what": "Wine and more", "amount": "₪90.00", "share": "₪45.00"},
        )
        for user in ("usr_george", "usr_dana")
    ]


def test_a_changed_expense_names_who_changed_it_not_the_payer() -> None:
    """The host may edit Dana's expense: "Dana changed it" would be false."""
    # Act
    tells = who_to_tell("update_expense", EXPENSE, tapper="Host")

    # Assert
    assert {(t.key, t.values["who"]) for t in tells} == {("notice_share_changed", "Host")}


def test_the_payer_without_a_share_hears_their_expense_changed() -> None:
    # Arrange - Dana paid; only George shares it
    expense = json.dumps(
        {
            "expense": {
                "description": "Wine",
                "amount": "₪90.00",
                "paid_by_id": "usr_dana",
                "shares": [{"user_id": "usr_george", "amount": "₪90.00"}],
            }
        }
    )

    # Act
    tells = who_to_tell("update_expense", expense, tapper="Host")

    # Assert
    assert [(t.eventer_user_id, t.key) for t in tells] == [
        ("usr_george", "notice_share_changed"),
        ("usr_dana", "notice_expense_changed"),
    ]


def test_other_tools_and_odd_results_tell_nobody() -> None:
    # Act + Assert
    assert (
        who_to_tell("add_item", EXPENSE, tapper="G"),
        who_to_tell("add_expense", "Error: no such event", tapper="G"),
        who_to_tell("record_payment", "[]", tapper="G"),
        # a renamed field tells nobody - it never breaks the tap
        who_to_tell("record_payment", '{"payment": {"amount": "₪5"}}', tapper="G"),
        who_to_tell("add_expense", '{"expense": {"shares": [{"uid": "x"}, 3]}}', tapper="G"),
    ) == ([], [], [], [], [])


def test_after_a_draw_every_guest_is_told_and_nothing_about_targets() -> None:
    # Arrange
    guests = json.dumps({"guests": [{"user_id": "usr_a"}, {"user_id": "usr_b"}, {"x": 1}]})

    # Act + Assert
    assert santa_tells(guests) == [Tell("usr_a", "notice_santa"), Tell("usr_b", "notice_santa")]


def test_every_notice_has_a_text_in_every_language() -> None:
    """The keys are looked up by name: a missing text would only show as a lost notice."""
    assert [key for key in NOTICE_KEYS for texts in TEXTS.values() if not hasattr(texts, key)] == []


def test_null_fields_tell_nobody_or_stay_empty_never_raise() -> None:
    """An odd result must never break the tap (front.py runs this after the calls)."""
    # Act
    no_shares = who_to_tell("add_expense", '{"expense": {"shares": null}}', tapper="G")
    a_number = who_to_tell("add_expense", '{"expense": {"shares": 3}}', tapper="G")
    no_amount = who_to_tell(
        "add_expense",
        '{"expense": {"amount": null, "shares": [{"user_id": "usr_a", "amount": null}]}}',
        tapper="G",
    )
    no_guests = santa_tells('{"guests": null}')

    # Assert - "None" never shows up in a message
    assert (
        no_shares,
        a_number,
        no_guests,
        no_amount[0].values["amount"],
        no_amount[0].values["share"],
    ) == (
        [],
        [],
        [],
        "",
        "",
    )


def test_grouping_one_message_per_person_never_the_tapper() -> None:
    """front._group: no I/O, so it's tested on its own."""
    # Arrange
    from eventer_agent.accounts import Contact
    from eventer_agent.front import _group  # pyright: ignore[reportPrivateUsage]
    from eventer_agent.notices import Notice

    contacts = {
        "usr_dana": Contact(2, "Dana", "ru"),
        "usr_george": Contact(1, "George", "en"),
    }
    beer = {"who": "George", "what": "Beer", "amount": "₪20", "share": "₪10"}
    tells = [
        Tell("usr_dana", "notice_share", beer),
        Tell("usr_dana", "notice_share", beer),  # a second, equal expense
        Tell("usr_dana", "notice_santa"),
        Tell("usr_dana", "notice_santa"),  # the same draw twice
        Tell("usr_george", "notice_share", beer),  # the tapper
        Tell("usr_nobody", "notice_santa"),  # no account here
    ]

    # Act
    notices, people = _group(tells, contacts, tapper=1)

    # Assert
    share = TEXTS["ru"].notice_share.format(**beer)
    assert (notices, list(people)) == (
        (Notice(2, f"{share}\n{share}\n{TEXTS['ru'].notice_santa}"),),
        [2],
    )


def test_only_the_host_is_told_who_joined() -> None:
    # Arrange - list_guests' shape: the host first
    guests = json.dumps(
        {
            "guests": [
                {"user_id": "usr_h", "display_name": "George", "role": "host"},
                {"user_id": "usr_d", "display_name": "Dana", "role": "guest"},
            ]
        }
    )

    # Act
    tells = host_tells(guests, who="Dana", title="New Year 2027")

    # Assert
    assert tells == [Tell("usr_h", "notice_joined", {"who": "Dana", "title": "New Year 2027"})]


@pytest.mark.parametrize(
    "guests_text",
    [
        "not json",
        '{"guests": null}',
        '{"guests": [{"user_id": "usr_h"}]}',  # no role: nobody
        '{"guests": [{"role": "host"}]}',  # no id: nobody
        '{"guests": [{"user_id": "", "role": "host"}]}',
    ],
    ids=["not json", "null", "no role", "no id", "empty id"],
)
def test_an_odd_guest_list_tells_nobody(guests_text: str) -> None:
    assert host_tells(guests_text, who="Dana", title="Party") == []
