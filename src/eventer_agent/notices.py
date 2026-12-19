"""Who else to tell after a confirmed action (B4c, George: "only the people involved").

From the server's own result - never from Claude:
- record_payment -> the other person: "Dana recorded that she paid you ₪50" (or "that you
  paid her" when Dana recorded money she received);
- add_expense / update_expense -> everyone with a share: their share;
- santa_draw -> the event's guests (the result has only a count; `GUESTS_LOOKUP` lists
  them): "the draw is done - if you take part, ask me who your target is". Never a target.
The person who tapped is never told (they just saw the answer). Only people with an
account here can be messaged (contacts); the text is in each one's own language.
Deleting an expense or a payment tells nobody yet (PLAN B4c).
"""

import json
from dataclasses import dataclass
from typing import Any

GUESTS_LOOKUP = "list_guests"  # after santa_draw, in the same connection
MAX_FIELD = 60


@dataclass(frozen=True)
class Tell:
    """One message to one eventer user: a text key in agent/texts.py and its values."""

    eventer_user_id: str
    key: str
    values: dict[str, str]


@dataclass(frozen=True)
class Notice:
    """A message the bot sends on its own, to someone's private chat."""

    telegram_user_id: int
    text: str


def _short(value: object) -> str:
    text = " ".join(str(value).split())
    return text[:MAX_FIELD] + "…" if len(text) > MAX_FIELD else text


def _json(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def who_to_tell(tool: str, result_text: str) -> list[Tell]:
    """The people a successful `tool` call affects, from its result."""
    result = _json(result_text)
    if tool == "record_payment" and isinstance(payment := result.get("payment"), dict):
        amount = _short(payment.get("amount", ""))
        return [
            Tell(
                payment["to_user_id"],
                "notice_paid_you",
                {"who": _short(payment["from_name"]), "amount": amount},
            ),
            Tell(
                payment["from_user_id"],
                "notice_you_paid",
                {"who": _short(payment["to_name"]), "amount": amount},
            ),
        ]
    if tool in ("add_expense", "update_expense") and isinstance(
        expense := result.get("expense"), dict
    ):
        key = "notice_share" if tool == "add_expense" else "notice_share_changed"
        values = {
            "who": _short(expense.get("paid_by", "")),
            "what": _short(expense.get("description", "")),
            "amount": _short(expense.get("amount", "")),
        }
        return [
            Tell(share["user_id"], key, {**values, "share": _short(share.get("amount", ""))})
            for share in expense.get("shares", [])
            if isinstance(share, dict) and isinstance(share.get("user_id"), str)
        ]
    return []


def santa_tells(guests_text: str) -> list[Tell]:
    """Everyone in the event, after a draw (the draw's result has only a count)."""
    guests = _json(guests_text).get("guests", [])
    return [
        Tell(guest["user_id"], "notice_santa", {})
        for guest in guests
        if isinstance(guest, dict) and isinstance(guest.get("user_id"), str)
    ]
