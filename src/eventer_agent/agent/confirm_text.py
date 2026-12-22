"""The line the BOT writes under a Confirm button, built from the stored call itself.

The tap runs the stored arguments, not Claude's words. If Claude wrote "₪340" while the
arguments say 3400, or another person, item or split, the person must see it before
tapping - so the bot adds one line of its own, e.g.
"➡️ Add an expense: amount 340 · "Wine" · contains alcohol · split among Dana, Alex".
Ids are shown as the names found for them (agent/names.py), never as ids; an id whose name
couldn't be found adds a warning instead. Amounts are shown as given, in the event's
currency.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from eventer_agent.agent.loop import Proposal, ProposedCall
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
        "take_part": "taking part",
        "not_take_part": "opting out",
        "exclusions": "{} pairs who can't draw each other",
        "to_user": "you paid {}",
        "from_user": "{} paid you",
        "split_names": "split among {}",
        "exclude_names": "not for {}",
        "contains": "contains {}",
        "currency": "currency {}",
        "unknown": "⚠️ I couldn't check which one - read the message above carefully",
    },
    "he": {
        "amount": "סכום {}",
        "budget": "תקציב {}",
        "est_cost": "עלות משוערת {}",
        "quantity": "×{}",
        "date": "תאריך {}",
        "split_among": "מתחלק בין {} אנשים",
        "exclude": "לא כולל {} אנשים",
        "take_part": "משתתף",
        "not_take_part": "יוצא מההגרלה",
        "exclusions": "{} זוגות שלא יגרילו זה את זה",
        "to_user": "שילמת ל{}",
        "from_user": "{} שילם לך",
        "split_names": "מתחלק בין {}",
        "exclude_names": "לא כולל את {}",
        "contains": "מכיל {}",
        "currency": "מטבע {}",
        "unknown": "⚠️ לא הצלחתי לבדוק במי או במה מדובר - קראו בעיון את ההודעה למעלה",
    },
    "ru": {
        "amount": "сумма {}",
        "budget": "бюджет {}",
        "est_cost": "примерная стоимость {}",
        "quantity": "×{}",
        "date": "дата {}",
        "split_among": "делится на {} человек",
        "exclude": "кроме {} человек",
        "take_part": "участвую",
        "not_take_part": "выхожу из игры",
        "exclusions": "пар, которые не тянут друг друга: {}",
        "to_user": "ты заплатил(а): {}",
        "from_user": "{} заплатил(а) тебе",
        "split_names": "делится между: {}",
        "exclude_names": "кроме: {}",
        "contains": "содержит: {}",
        "currency": "валюта {}",
        "unknown": (
            "⚠️ Не получилось проверить, о ком или о чём речь - внимательно прочитай сообщение выше"
        ),
    },
}
TEXT_FIELDS = ("title", "name", "description", "location", "unit", "category", "notes")
# eventer-mcp's consumption labels, in the person's language (they decide who shares).
LABEL_WORDS: dict[Lang, dict[str, str]] = {
    "en": {},
    "he": {"meat": "בשר", "fish": "דגים", "pork": "חזיר", "alcohol": "אלכוהול", "dairy": "חלב"},
    "ru": {
        "meat": "мясо",
        "fish": "рыба",
        "pork": "свинина",
        "alcohol": "алкоголь",
        "dairy": "молочное",
    },
}


def _quoted(value: str) -> str:
    value = " ".join(value.split())
    return f'"{value[:MAX_TEXT]}…"' if len(value) > MAX_TEXT else f'"{value}"'


def _plain(value: str) -> str:
    """A name from the server, safe on one line."""
    value = " ".join(value.split())
    return value[:MAX_TEXT] + "…" if len(value) > MAX_TEXT else value


def confirm_line(proposal: Proposal, lang: Lang) -> str:
    """The block under the button: one "➡️" line per call, and the warning once if any id
    couldn't be checked."""
    described = [call_line(call, proposal.names, lang) for call in proposal.calls]
    block = "\n".join(grouped([("➡️", line) for line, _ in described]))
    unknown = any(missing for _, missing in described)
    return f"{block}\n{LABELS[lang]['unknown']}" if unknown else block


def grouped(marked: Sequence[tuple[str, str]]) -> list[str]:
    """(mark, line) pairs as lines. Lines of the same action in a row share one heading
    (George, 2026-12-22: "Add an expense" once is enough):
        ➡️ Add an expense (×2):
        • amount 20 · "Steaks"
        • amount 80 · "Cheese"
    With different marks (one done, one refused) each line keeps its own mark instead of
    the bullet."""
    lines: list[str] = []
    start = 0
    while start < len(marked):
        action, colon, _ = marked[start][1].partition(": ")
        end = start + 1
        while colon and end < len(marked):
            other, other_colon, _ = marked[end][1].partition(": ")
            if other != action or not other_colon:
                break
            end += 1
        run = marked[start:end]
        if len(run) == 1:
            lines.append(f"{run[0][0]} {run[0][1]}")
        else:
            same = len({mark for mark, _ in run}) == 1
            lines.append(
                f"{run[0][0]} {action} (×{len(run)}):" if same else f"{action} (×{len(run)}):"
            )
            lines += [f"{'•' if same else mark} {line.partition(': ')[2]}" for mark, line in run]
        start = end
    return lines


def call_line(call: ProposedCall, names: Mapping[str, str], lang: Lang) -> tuple[str, bool]:
    """One call in plain words (no arrow), and whether an id's name was missing. Also
    kept with the stored action: the reply after the tap repeats it with ✅ / ❌."""
    labels = LABELS[lang]
    args: dict[str, Any] = call.arguments
    details: list[str] = []
    unknown = False

    def name_of(key: str) -> str | None:
        nonlocal unknown
        value = names.get(key)
        if value is None:
            unknown = True
            return None
        return _plain(value)

    for key in ("amount", "budget", "est_cost"):
        if args.get(key) not in (None, ""):
            details.append(labels[key].format(args[key]))
    for key in ("user_id", "item_id", "expense_id", "payment_id"):  # who or which
        if isinstance(args.get(key), str):
            found = name_of(args[key])
            if found is not None:
                details.append(found if key == "user_id" else f'"{found}"')
    for key in TEXT_FIELDS:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            details.append(_quoted(value))
    if args.get("quantity") is not None:
        details.append(labels["quantity"].format(args["quantity"]))
    if args.get("date"):
        details.append(labels["date"].format(args["date"]))
    if isinstance(args.get("contains"), list) and args["contains"]:
        words = LABEL_WORDS[lang]
        details.append(
            labels["contains"].format(
                ", ".join(words.get(str(x), str(x)) for x in args["contains"])
            )
        )
    if isinstance(args.get("currency"), str) and args["currency"]:
        details.append(labels["currency"].format(args["currency"]))
    for key, label in (("split_among", "split_names"), ("exclude", "exclude_names")):
        if isinstance(args.get(key), list) and args[key]:
            people = [name_of(person) for person in args[key] if isinstance(person, str)]
            known = [person for person in people if person is not None]
            if len(known) == len(people):
                details.append(labels[label].format(", ".join(known)))
            else:
                details.append(labels[key].format(len(people)))
    if isinstance(args.get("exclusions"), list) and args["exclusions"]:
        details.append(labels["exclusions"].format(len(args["exclusions"])))
    for key in ("to_user", "from_user"):
        if isinstance(args.get(key), str):
            found = name_of(args[key])
            details.append(labels[key].format(found if found is not None else "?"))
    if isinstance(args.get("take_part"), bool):
        details.append(labels["take_part" if args["take_part"] else "not_take_part"])
    action = tool_words(call.tool, lang)
    action = action[:1].upper() + action[1:]
    return (f"{action}: {' · '.join(details)}" if details else action), unknown
