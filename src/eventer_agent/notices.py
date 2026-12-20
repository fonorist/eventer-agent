"""Who else to tell after a confirmed action (B4c, George: "only the people involved").

From the server's own results - never from Claude:
- record_payment -> the other side: "George recorded that he paid you ₪50" (or "that you
  paid him" when George recorded money he received);
- add_expense -> everyone with a share: their share;
- update_expense -> everyone with a share (their share now), and the payer if they have
  none (the host may edit someone else's expense);
- santa_draw -> the event's guests (the result has only a count; front.py reads the guest
  list): "the draw is done - if you take part, ask me who your target is". Never a target.
- someone JOINED (front.py, after join_event) -> only the event's host: "Dana joined ...".
`who` is always the person who TAPPED (the host may change Dana's expense: "Dana changed
it" would be false). The tapper and people without an account here are skipped by
front.py, which also groups everything one person gets from one tap into ONE message.

Not told (PLAN B4c): deleting an expense or a payment; someone a changed expense no longer
includes; calls of a batch before a break-off are told (front.py), the broken one isn't.
Reads eventer-mcp's result shapes (`payment`, `expense.shares`, `guests`) leniently: a
renamed field tells nobody, it never breaks the tap. Re-check with eventer-mcp's schemas
when it changes (as names.py).
"""

import json
from dataclasses import dataclass, field
from typing import Any, Literal, get_args

NoticeKey = Literal[
    "notice_paid_you",
    "notice_you_paid",
    "notice_share",
    "notice_share_changed",
    "notice_expense_changed",
    "notice_santa",
    "notice_joined",
]
NOTICE_KEYS: tuple[NoticeKey, ...] = get_args(NoticeKey)
GUESTS_LOOKUP = "list_guests"  # after santa_draw
MAX_FIELD = 60


@dataclass(frozen=True)
class Tell:
    """One line for one eventer user: a text key in agent/texts.py and its values."""

    eventer_user_id: str
    key: NoticeKey
    values: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Notice:
    """A message the bot sends on its own, to someone's private chat."""

    telegram_user_id: int
    text: str


def _short(value: object) -> str:
    text = "" if value is None else " ".join(str(value).split())
    return text[:MAX_FIELD] + "…" if len(text) > MAX_FIELD else text


def _json(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _id(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def who_to_tell(tool: str, result_text: str, *, tapper: str) -> list[Tell]:
    """The people a successful `tool` call affects, from its result. `tapper`: the name of
    the person who confirmed it."""
    result = _json(result_text)
    who = _short(tapper)
    payment = result.get("payment")
    if tool == "record_payment" and isinstance(payment, dict):
        amount = _short(payment.get("amount"))
        tells = []
        if receiver := _id(payment.get("to_user_id")):
            tells.append(Tell(receiver, "notice_paid_you", {"who": who, "amount": amount}))
        if sender := _id(payment.get("from_user_id")):
            tells.append(Tell(sender, "notice_you_paid", {"who": who, "amount": amount}))
        return tells
    expense = result.get("expense")
    if tool in ("add_expense", "update_expense") and isinstance(expense, dict):
        values = {
            "who": who,
            "what": _short(expense.get("description")),
            "amount": _short(expense.get("amount")),
        }
        key: NoticeKey = "notice_share" if tool == "add_expense" else "notice_share_changed"
        shares = expense.get("shares")
        tells = [
            Tell(user, key, {**values, "share": _short(share.get("amount"))})
            for share in (shares if isinstance(shares, list) else [])
            if isinstance(share, dict) and (user := _id(share.get("user_id")))
        ]
        payer = _id(expense.get("paid_by_id"))
        if tool == "update_expense" and payer and payer not in {t.eventer_user_id for t in tells}:
            tells.append(Tell(payer, "notice_expense_changed", values))
        return tells
    return []


def host_tells(guests_text: str, *, who: str, title: str) -> list[Tell]:
    """After someone joined: the event's host only (George: "only the host")."""
    guests = _json(guests_text).get("guests")
    if not isinstance(guests, list):
        return []
    values = {"who": _short(who), "title": _short(title)}
    return [
        Tell(user, "notice_joined", values)
        for guest in guests
        if isinstance(guest, dict)
        and guest.get("role") == "host"
        and (user := _id(guest.get("user_id")))
    ]


def santa_tells(guests_text: str) -> list[Tell]:
    """Everyone in the event, after a draw (the draw's result has only a count)."""
    guests = _json(guests_text).get("guests")
    if not isinstance(guests, list):
        return []
    return [
        Tell(user, "notice_santa")
        for guest in guests
        if isinstance(guest, dict) and (user := _id(guest.get("user_id")))
    ]
