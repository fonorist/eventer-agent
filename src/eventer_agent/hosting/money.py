"""💰 written by the bot itself (B4g, George 2026-12-22): every expense, what was already
paid back, and who pays whom - straight from eventer-mcp's list_expenses and settle_up, so
the numbers are exact on any model (Claude retelling them could flip a direction).

The direction is said in WORDS ("Dana pays George", "משלם/ת: ... מקבל/ת: ..."), never with
an arrow: in a line of Hebrew names "→" isn't mirrored and reads the other way round
(review). Each line starts with the language's direction mark, so names in another script
don't turn the line around."""

from typing import Any

from eventer_agent.agent.texts import TEXTS, Lang

MAX_LINE = 60  # a description or name longer than this is cut
MARK: dict[Lang, str] = {"en": "\u200e", "ru": "\u200e", "he": "\u200f"}  # LRM / RLM


def money_view(title: str, expenses: dict[str, Any], settle: dict[str, Any], lang: Lang) -> str:
    """One event's block. `expenses` / `settle`: the tools' JSON results."""
    texts = TEXTS[lang]
    mark = MARK[lang]

    def item(line: str) -> str:
        return f"{mark}• {line}"

    lines = [f"{mark}💰 {_plain(title)}"]
    spent = expenses.get("expenses") or []
    paid = expenses.get("payments") or []
    if not spent and not paid:
        lines.append(texts.money_no_expenses)
        return "\n".join(lines)
    if spent:
        lines.append(texts.money_expenses)
        lines += [
            item(
                texts.money_expense_line.format(
                    what=_plain(e["description"]),
                    amount=_amount(e["amount"]),
                    who=_plain(e["paid_by"]),
                )
            )
            for e in spent
        ]
        lines.append(texts.money_total.format(amount=_amount(str(expenses.get("total", "")))))
    if paid:
        lines += ["", texts.money_paid]
        lines += [
            item(
                texts.money_paid_line.format(
                    payer=_plain(p["from_name"]),
                    payee=_plain(p["to_name"]),
                    amount=_amount(p["amount"]),
                )
            )
            for p in paid
        ]
    transfers = settle.get("transfers") or []
    lines += ["", texts.money_who_pays if transfers else texts.money_even]
    lines += [
        item(
            texts.money_transfer_line.format(
                payer=_plain(t["payer"]), payee=_plain(t["payee"]), amount=_amount(t["amount"])
            )
        )
        for t in transfers
    ]
    return "\n".join(lines)


def _amount(formatted: str) -> str:
    """eventer-mcp's "₪1,500.00" without the zero cents: "₪1,500" ("₪12.50" stays)."""
    return formatted.removesuffix(".00")


def _plain(value: str) -> str:
    value = " ".join(str(value).split())
    return value[:MAX_LINE] + "…" if len(value) > MAX_LINE else value
