"""The line the BOT writes under a Confirm button, built from the stored call itself.

The tap runs the stored arguments, not Claude's words. If Claude wrote "₪340" while the
arguments say 3400 (or another split), the person must see it before tapping - so the bot
adds one line of its own: "➡️ Add an expense: amount 340 · "Wine" · split among 3 people".
Ids are never shown (they mean nothing to a person); a field the bot doesn't know is left
out. Amounts are shown as given, in the event's currency.
"""

from typing import Any

from eventer_agent.agent.loop import Proposal
from eventer_agent.agent.texts import Lang, tool_words

MAX_TEXT = 60  # a quoted name or description longer than this is cut

LABELS: dict[Lang, dict[str, str]] = {
    "en": {
        "amount": "amount {}",
        "budget": "budget {}",
        "est_cost": "estimated cost {}",
        "quantity": "×{}",
        "date": "date {}",
        "split_among": "split among {} people",
        "exclude": "not for {} people",
        "to_user": "money you paid to another guest",
        "from_user": "money another guest paid you",
        "take_part": "taking part",
        "not_take_part": "opting out",
        "exclusions": "{} pairs who can't draw each other",
    },
    "he": {
        "amount": "סכום {}",
        "budget": "תקציב {}",
        "est_cost": "עלות משוערת {}",
        "quantity": "×{}",
        "date": "תאריך {}",
        "split_among": "מתחלק בין {} אנשים",
        "exclude": "לא כולל {} אנשים",
        "to_user": "כסף ששילמת לאורח אחר",
        "from_user": "כסף שאורח אחר שילם לך",
        "take_part": "משתתף",
        "not_take_part": "יוצא מההגרלה",
        "exclusions": "{} זוגות שלא יגרילו זה את זה",
    },
    "ru": {
        "amount": "сумма {}",
        "budget": "бюджет {}",
        "est_cost": "примерная стоимость {}",
        "quantity": "×{}",
        "date": "дата {}",
        "split_among": "делится на {} человек",
        "exclude": "кроме {} человек",
        "to_user": "деньги, которые ты отдал другому гостю",
        "from_user": "деньги, которые другой гость отдал тебе",
        "take_part": "участвую",
        "not_take_part": "выхожу из игры",
        "exclusions": "пар, которые не тянут друг друга: {}",
    },
}
TEXT_FIELDS = ("title", "name", "description", "location", "unit", "category", "notes")


def _quoted(value: str) -> str:
    value = " ".join(value.split())
    return f'"{value[:MAX_TEXT]}…"' if len(value) > MAX_TEXT else f'"{value}"'


def confirm_line(proposal: Proposal, lang: Lang) -> str:
    labels = LABELS[lang]
    args: dict[str, Any] = proposal.arguments
    details: list[str] = []
    for key in ("amount", "budget", "est_cost"):
        if args.get(key) not in (None, ""):
            details.append(labels[key].format(args[key]))
    for key in TEXT_FIELDS:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            details.append(_quoted(value))
    if args.get("quantity") is not None:
        details.append(labels["quantity"].format(args["quantity"]))
    if args.get("date"):
        details.append(labels["date"].format(args["date"]))
    for key in ("split_among", "exclude", "exclusions"):
        if isinstance(args.get(key), list) and args[key]:
            details.append(labels[key].format(len(args[key])))
    for key in ("to_user", "from_user"):
        if args.get(key):
            details.append(labels[key])
    if isinstance(args.get("take_part"), bool):
        details.append(labels["take_part" if args["take_part"] else "not_take_part"])
    action = tool_words(proposal.tool, lang)
    action = action[:1].upper() + action[1:]
    return f"➡️ {action}: {' · '.join(details)}" if details else f"➡️ {action}"
