"""Who and which an action is about, for the bot's own line under a Confirm button.

A proposed call names people and records by id (usr_..., itm_..., exp_..., pay_...).
The line must say "Remove a guest: Dana", not just "Remove a guest" - the tap runs the
id, so a wrong id must be visible. Names come, without any extra Claude call:
1. from this answer's own tool results (Claude has to look an id up before using it, so
   the name is usually there already);
2. else from one read-only lookup per kind over the still-open connection (guests,
   shopping list, expenses), in the call's event - or in the person's events (at most
   MAX_EVENTS) when the call has no event id.
An id still not found stays unknown: the line then says it couldn't check which one.
Lookups are best effort only against TOOL errors (a refused lookup leaves names unknown).
A broken connection fails the whole answer like any other call: the real MCP client
sends from its own task, so the caller is cancelled (not caught here) - acceptable, a tap
would hit the same broken server.

The pairing of an id with its name (`_walk`) follows eventer-mcp's result shapes (checked
against every result type: guests, claims, shares, balances, shopping lines, items,
expenses, payments; events have a title and are left alone). Re-check it whenever
eventer-mcp adds a result type: a wrong pairing would show a wrong name without a warning.
"""

import json
from collections.abc import Awaitable, Callable, Iterable, Sequence
from typing import Any

from eventer_agent.gateway.mcp_client import ToolOutcome

Call = Callable[[str, dict[str, object]], Awaitable[ToolOutcome]]

ONE_ID_KEYS = ("user_id", "to_user", "from_user", "item_id", "expense_id", "payment_id")
LIST_KEYS = ("split_among", "exclude")
# Where an id's kind is listed (prefixes as eventer-mcp makes them).
LOOKUPS = {
    "usr_": "list_guests",
    "itm_": "shopping_list",
    "exp_": "list_expenses",
    "pay_": "list_expenses",
}
MAX_EVENTS = 3


def ids_in(arguments: dict[str, Any]) -> set[str]:
    found = {arguments[key] for key in ONE_ID_KEYS if isinstance(arguments.get(key), str)}
    for key in LIST_KEYS:
        if isinstance(arguments.get(key), list):
            found.update(value for value in arguments[key] if isinstance(value, str))
    return found


def _walk(value: Any, names: dict[str, str]) -> None:
    if isinstance(value, list):
        for part in value:
            _walk(part, names)
        return
    if not isinstance(value, dict):
        return
    for id_key, name_key in (
        ("paid_by_id", "paid_by"),  # an expense's payer
        ("from_user_id", "from_name"),  # a payment
        ("to_user_id", "to_name"),
        ("item_id", "name"),  # a shopping-list line
        ("item_id", "item_name"),  # an expense linked to an item
    ):
        if isinstance(value.get(id_key), str) and isinstance(value.get(name_key), str):
            names.setdefault(value[id_key], value[name_key])
    if isinstance(value.get("user_id"), str):  # a guest, a claim, a share
        label = value.get("display_name") or value.get("name")
        if isinstance(label, str):
            names.setdefault(value["user_id"], label)
    if isinstance(value.get("id"), str):
        if "from_name" in value and "to_name" in value:  # a payment
            names.setdefault(
                value["id"], f"{value.get('amount', '')} {value['from_name']} → {value['to_name']}"
            )
        else:  # an item (name) or an expense (description)
            label = value.get("name") or value.get("description")
            if isinstance(label, str):
                names.setdefault(value["id"], label)
    for part in value.values():
        _walk(part, names)


def names_in(results: Iterable[str]) -> dict[str, str]:
    """id -> name from tool results (eventer-mcp's results are JSON text)."""
    names: dict[str, str] = {}
    for text in results:
        try:
            _walk(json.loads(text), names)
        except ValueError:
            continue  # an error message, not JSON
    return names


async def names_for(
    arguments: Sequence[dict[str, Any]], earlier: Iterable[str], call: Call
) -> dict[str, str]:
    """The names of the ids in the calls' `arguments` that could be found (see the module
    notes). All calls at once: each kind is looked up once per event, not once per call."""
    wanted: set[str] = set().union(*(ids_in(args) for args in arguments))
    names = {key: name for key, name in names_in(earlier).items() if key in wanted}
    missing = wanted - names.keys()
    tools = sorted(
        {tool for key in missing for prefix, tool in LOOKUPS.items() if key.startswith(prefix)}
    )
    if not tools:
        return names
    try:
        events = await _events(arguments, call)
        for event_id in events:
            for tool in tools:
                outcome = await call(tool, {"event_id": event_id})
                if not outcome.is_error:
                    found = names_in([outcome.text])
                    names.update({key: found[key] for key in missing if key in found})
    except Exception:  # noqa: BLE001 - a tool-level failure: names stay unknown (see above)
        pass
    return names


async def _events(arguments: Sequence[dict[str, Any]], call: Call) -> list[str]:
    named = [a["event_id"] for a in arguments if isinstance(a.get("event_id"), str)]
    if named:
        return list(dict.fromkeys(named))[:MAX_EVENTS]
    outcome = await call("list_my_events", {})
    if outcome.is_error:
        return []
    events = json.loads(outcome.text).get("events", [])
    return [event["id"] for event in events if isinstance(event.get("id"), str)][:MAX_EVENTS]
