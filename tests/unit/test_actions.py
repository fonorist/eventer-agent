"""Reading stored actions (actions.py); storing and taking them runs against a real
database in tests/integration/test_join.py."""

from eventer_agent.actions import TakenCall, _calls_of  # pyright: ignore[reportPrivateUsage]


def test_a_waiting_action_stored_before_batches_reads_as_one_call() -> None:
    """Rows written before one button could hold several calls kept a single call's
    arguments as a dict (a deploy inside a button's 15 minutes can leave one)."""
    # Act + Assert - read as one call, its line in plain words
    assert _calls_of("add_expense", {"amount": 5}) == (
        TakenCall("add_expense", {"amount": 5}, "Add an expense"),
    )


def test_stored_calls_keep_their_lines() -> None:
    # Arrange
    stored = [{"tool": "delete_item", "arguments": {"item_id": "itm_a"}, "line": "Delete an item"}]

    # Act + Assert
    assert _calls_of("delete_item", stored) == (
        TakenCall("delete_item", {"item_id": "itm_a"}, "Delete an item"),
    )


def test_an_old_row_reads_in_its_own_language() -> None:
    # Act + Assert
    assert _calls_of("add_expense", {"amount": 5}, "ru")[0].line == "Добавить расход"
