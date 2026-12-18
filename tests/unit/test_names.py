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
    assert names_in([EXPENSES, "Error: not JSON"]) == {
        "exp_meat": "Meat",
        "usr_dana": "Dana",
        "itm_steak": "Steak",
        "usr_alex": "Alex",
        "pay_1": "₪50.00 Alex → Dana",
    }


def test_the_ids_an_action_uses() -> None:
    arguments = {"event_id": "evt_a", "to_user": "usr_dana", "split_among": ["usr_alex", 3]}
    assert ids_in(arguments) == {"usr_dana", "usr_alex"}  # not the event, not junk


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
    server = FakeServer({})

    names = await names_for({"expense_id": "exp_meat"}, [EXPENSES], server.call)

    assert (names, server.calls) == ({"exp_meat": "Meat"}, [])


@pytest.mark.anyio
async def test_a_failing_lookup_only_leaves_the_name_unknown() -> None:
    server = FakeServer({"list_guests": ConnectionError("down")})

    names = await names_for({"event_id": "evt_a", "user_id": "usr_x"}, [], server.call)

    assert (names, server.calls) == ({}, [("list_guests", {"event_id": "evt_a"})])


@pytest.mark.anyio
async def test_without_an_event_the_persons_events_are_searched() -> None:
    events = json.dumps({"events": [{"id": f"evt_{n}"} for n in range(5)]})
    server = FakeServer(
        {
            "list_my_events": ToolOutcome(text=events, is_error=False),
            "list_expenses": ToolOutcome(text=EXPENSES, is_error=False),
        }
    )

    names = await names_for({"payment_id": "pay_1"}, [], server.call)

    # found; at most 3 events searched
    assert (names, len(server.calls)) == ({"pay_1": "₪50.00 Alex → Dana"}, 4)


@pytest.mark.anyio
async def test_refused_lookups_and_unknown_kinds_find_nothing() -> None:
    server = FakeServer({"list_my_events": ToolOutcome(text="Error", is_error=True)})

    names = await names_for({"item_id": "itm_x", "user_id": "odd_id"}, [], server.call)

    assert (names, server.calls) == ({}, [("list_my_events", {})])
