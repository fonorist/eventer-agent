"""💰 written by the bot itself (B4g, George 2026-12-22): every expense, what was already
paid back, and who pays whom - straight from eventer-mcp's list_expenses and settle_up, so
the numbers are exact on any model (Claude retelling them could flip a direction)."""

from typing import Any

from eventer_agent.agent.texts import TEXTS, Lang

MAX_LINE = 60  # a description longer than this is cut


def money_view(title: str, expenses: dict[str, Any], settle: dict[str, Any], lang: Lang) -> str:
    """One event's block. `expenses` / `settle`: the tools' JSON results."""
    texts = TEXTS[lang]
    lines = [f"💰 {_plain(title)}"]
    spent = expenses.get("expenses") or []
    paid = expenses.get("payments") or []
    if not spent and not paid:
        lines.append(texts.money_no_expenses)
        return "\n".join(lines)
    if spent:
        lines.append(texts.money_expenses)
        lines += [
            f"• {_plain(e['description'])} — {_amount(e['amount'])} — {_plain(e['paid_by'])}"
            for e in spent
        ]
        lines.append(texts.money_total.format(amount=_amount(str(expenses.get("total", "")))))
    if paid:
        lines += ["", texts.money_paid]
        lines += [
            f"• {_plain(p['from_name'])} → {_plain(p['to_name'])} {_amount(p['amount'])}"
            for p in paid
        ]
    transfers = settle.get("transfers") or []
    lines += ["", texts.money_who_pays if transfers else texts.money_even]
    lines += [
        f"• {_plain(t['payer'])} → {_plain(t['payee'])} {_amount(t['amount'])}" for t in transfers
    ]
    return "\n".join(lines)


def _amount(formatted: str) -> str:
    """eventer-mcp's "₪1,500.00" without the zero cents: "₪1,500" ("₪12.50" stays)."""
    return formatted.removesuffix(".00")


def _plain(value: str) -> str:
    value = " ".join(str(value).split())
    return value[:MAX_LINE] + "…" if len(value) > MAX_LINE else value
