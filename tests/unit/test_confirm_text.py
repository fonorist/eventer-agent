"""The bot's own line under a Confirm button (agent/confirm_text.py)."""

import pytest

from eventer_agent.agent.confirm_text import MAX_TEXT, confirm_line
from eventer_agent.agent.loop import Proposal


@pytest.mark.parametrize(
    ("proposal", "lang", "line"),
    [
        (  # the stored amount, never Claude's: 3400 shows as 3400
            Proposal(
                "add_expense",
                {
                    "event_id": "evt_a",
                    "amount": 3400,
                    "description": "Wine",
                    "split_among": ["usr_a", "usr_b", "usr_c"],
                },
            ),
            "en",
            '➡️ Add an expense: amount 3400 · "Wine" · split among 3 people',
        ),
        (
            Proposal("record_payment", {"event_id": "evt_a", "amount": "60", "to_user": "usr_b"}),
            "en",
            "➡️ Record a payment: amount 60 · money you paid to another guest",
        ),
        (
            Proposal("set_santa_participation", {"event_id": "evt_a", "take_part": False}),
            "en",
            "➡️ Change Secret Santa participation: opting out",
        ),
        (Proposal("delete_item", {"item_id": "itm_a"}), "en", "➡️ Delete an item"),
        (
            Proposal("add_expense", {"event_id": "evt_a", "amount": 340, "description": "יין"}),
            "he",
            '➡️ הוספת הוצאה: סכום 340 · "יין"',
        ),
        (
            Proposal("add_expense", {"event_id": "evt_a", "amount": 340, "exclude": ["usr_a"]}),
            "ru",
            "➡️ Добавить расход: сумма 340 · кроме 1 человек",
        ),
    ],
    ids=["money_split", "payment_sent", "santa_out", "no_details", "hebrew", "russian"],
)
def test_the_line_shows_the_stored_call(proposal: Proposal, lang: str, line: str) -> None:
    assert confirm_line(proposal, lang) == line  # type: ignore[arg-type]


def test_ids_never_show_and_long_text_is_cut() -> None:
    line = confirm_line(
        Proposal("update_item", {"item_id": "itm_secret1", "name": "x" * 200}), "en"
    )
    assert ("itm_secret1" in line, f'"{"x" * MAX_TEXT}…"' in line) == (False, True)
