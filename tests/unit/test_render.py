"""Fitting replies into Telegram messages (bot/render.py)."""

from eventer_agent.bot.render import TELEGRAM_LIMIT, split_for_telegram, utf16_len


def test_short_text_is_one_message() -> None:
    # Act + Assert
    assert split_for_telegram("hello") == ["hello"]


def test_long_text_is_cut_at_line_breaks_under_the_limit() -> None:
    # Arrange
    lines = [f"line {n} " + "x" * 50 for n in range(200)]

    # Act
    parts = split_for_telegram("\n".join(lines))

    # Assert - nothing lost, every part fits, cut on whole lines
    assert (
        len(parts) > 1,
        all(utf16_len(part) <= TELEGRAM_LIMIT for part in parts),
        "\n".join(parts).split("\n") == lines,
    ) == (True, True, True)


def test_a_line_longer_than_the_limit_is_cut_hard() -> None:
    # Act
    parts = split_for_telegram("y" * (TELEGRAM_LIMIT + 10))

    # Assert
    assert [len(part) for part in parts] == [TELEGRAM_LIMIT, 10]


def test_emoji_count_double_like_telegram_counts_them() -> None:
    """3000 emoji = 3000 Python characters but 6000 UTF-16 units: over Telegram's limit."""
    # Arrange
    text = "🎉" * 3000

    # Act
    parts = split_for_telegram(text)

    # Assert - each part fits in UTF-16 units, and nothing is lost or split mid-emoji
    assert ([utf16_len(part) for part in parts], "".join(parts)) == ([4096, 1904], text)
