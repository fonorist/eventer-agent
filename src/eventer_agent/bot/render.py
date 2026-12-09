"""Fitting replies into Telegram messages.

Telegram's 4096 limit counts UTF-16 code units, not Python characters: most emoji are 2
units, so a reply full of 🎉 would pass a len() check and still be refused.
"""

TELEGRAM_LIMIT = 4096  # UTF-16 code units per message


def utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _fit(text: str, limit: int) -> int:
    """The largest index i such that text[:i] fits into `limit` UTF-16 units."""
    units = 0
    for index, char in enumerate(text):
        units += 2 if ord(char) > 0xFFFF else 1
        if units > limit:
            return index
    return len(text)


def split_for_telegram(text: str, limit: int = TELEGRAM_LIMIT) -> list[str]:
    """Cut at line breaks where possible; a single over-long line is cut hard."""
    parts: list[str] = []
    rest = text
    while utf16_len(rest) > limit:
        cut = _fit(rest, limit)
        line_break = rest.rfind("\n", 0, cut)
        if line_break > 0:
            cut = line_break
        parts.append(rest[:cut])
        rest = rest[cut:].lstrip("\n")
    parts.append(rest)
    return parts
