"""Finding the names of the ids an action uses (agent/names.py)."""

import json
from typing import Any

import pytest

from eventer_agent.agent.names import ids_in, names_for, names_in
from eventer_agent.gateway.mcp_client import ToolOutcome

EXPENSES = json.dumps(
    {
        "expenses": [
            {
                "id": "exp_meat",
                "description": "Meat",
                "paid_by_id": "usr_dana",
                "paid_by": "Dana",
                "item_id": "itm_steak",
                "item_name": "Steak",
                "shares": [{"user_id": "usr_alex", "name": "Alex", "amount": "₪50"}],
            }
        ],
        "payments": [
            {
                "id": "pay_1",
                "from_user_id": "usr_alex",
                "from_name": "Alex",
                "to_user_id": "usr_dana",
                "to_name": "Dana",
                "amount": "₪50.00",
            }
        ],
    }
)


def test_names_come_from_every_shape_the_server_returns() -> None:
    # Act + Assert - an error text (not JSON) is skipped
    assert names_in([EXPENSES, "Error: not JSON"]) == {
        "exp_meat": "Meat",
        "usr_dana": "Dana",
        "itm_steak": "Steak",
        "usr_alex": "Alex",
        "pay_1": "₪50.00 Alex → Dana",
    }


def test_the_ids_an_action_uses() -> None:
    # Arrange
    arguments = {"event_id": "evt_a", "to_user": "usr_dana", "split_among": ["usr_alex", 3]}

    # Act + Assert - not the event, not junk
    assert ids_in(arguments) == {"usr_dana", "usr_alex"}


class FakeServer:
    def __init__(self, answers: dict[str, ToolOutcome | Exception]) -> None:
        self.answers = answers
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call(self, name: str, arguments: dict[str, object]) -> ToolOutcome:
        self.calls.append((name, arguments))
        answer = self.answers[name]
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.mark.anyio
async def test_found_in_the_answer_means_no_lookup() -> None:
    # Arrange
    server = FakeServer({})

    # Act
    names = await names_for([{"expense_id": "exp_meat"}], [EXPENSES], server.call)

    # Assert
    assert (names, server.calls) == ({"exp_meat": "Meat"}, [])


@pytest.mark.anyio
async def test_a_tool_level_lookup_failure_leaves_the_name_unknown() -> None:
    """Only what reaches names_for as an exception. A broken CONNECTION with the real MCP
    client cancels the caller instead and fails the whole answer (see names.py) - this
    fake can't show that, and doesn't claim to."""
    # Arrange
    server = FakeServer({"list_guests": RuntimeError("lookup failed")})

    # Act
    names = await names_for([{"event_id": "evt_a", "user_id": "usr_x"}], [], server.call)

    # Assert
    assert (names, server.calls) == ({}, [("list_guests", {"event_id": "evt_a"})])


@pytest.mark.anyio
async def test_without_an_event_the_persons_events_are_searched() -> None:
    # Arrange
    events = json.dumps({"events": [{"id": f"evt_{n}"} for n in range(5)]})
    server = FakeServer(
        {
            "list_my_events": ToolOutcome(text=events, is_error=False),
            "list_expenses": ToolOutcome(text=EXPENSES, is_error=False),
        }
    )

    # Act
    names = await names_for([{"payment_id": "pay_1"}], [], server.call)

    # Assert - found; at most 3 events searched
    assert (names, len(server.calls)) == ({"pay_1": "₪50.00 Alex → Dana"}, 4)


@pytest.mark.anyio
async def test_refused_lookups_and_unknown_kinds_find_nothing() -> None:
    # Arrange
    server = FakeServer({"list_my_events": ToolOutcome(text="Error", is_error=True)})

    # Act
    names = await names_for([{"item_id": "itm_x", "user_id": "odd_id"}], [], server.call)

    # Assert
    assert (names, server.calls) == ({}, [("list_my_events", {})])


@pytest.mark.anyio
async def test_several_calls_look_each_kind_up_once() -> None:
    """Five splits on one event: one list_guests, not five (a cold server is slow)."""
    # Arrange
    guests = json.dumps(
        {"guests": [{"user_id": f"usr_{n}", "display_name": f"G{n}"} for n in range(5)]}
    )
    server = FakeServer({"list_guests": ToolOutcome(text=guests, is_error=False)})
    calls = [{"event_id": "evt_a", "split_among": [f"usr_{n}"]} for n in range(5)]

    # Act
    names = await names_for(calls, [], server.call)

    # Assert
    assert (len(names), server.calls) == (5, [("list_guests", {"event_id": "evt_a"})])
