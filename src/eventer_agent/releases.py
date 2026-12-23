"""Versions and their patch notes (George, 2026-12-23: "all changes from now we deploy with
versions"). Each deploy of a block of changes bumps `__version__` (and pyproject.toml) and
adds a Release here, newest LAST. After the deploy the bot sends the newest release's notes
by itself to everyone in an event (announce.py), in their language, once; hosts also get the
hosts' part. A release with notify=False (a fix nobody needs to hear about) sends nothing.
/whatsnew shows the newest notes again. A test fails if the current version has no Release,
or a notifying one lacks a language - so a deploy can't forget its notes.

The notes are Telegram HTML (George, 2026-12-23: "format it much better"): <b>, <i>,
<blockquote> only, a blank line between sections, the examples in italics. They're our own
text - never put anything a person typed into them (it would need escaping)."""

from dataclasses import dataclass

from eventer_agent.agent.texts import Lang
from eventer_agent.reminders import marked


@dataclass(frozen=True)
class Release:
    version: str
    notify: bool  # False: nothing is sent (a quiet fix); /whatsnew still shows the last notes
    everyone: dict[Lang, str]  # for every guest
    hosts: dict[Lang, str]  # added for someone hosting an event ({} = nothing extra)


RELEASES: tuple[Release, ...] = (
    Release(
        version="0.2.0",
        notify=True,
        everyone={
            "en": (
                "🎉 <b>EventerBot 0.2.0 — what's new</b>\n"
                "\n"
                "🎵 <b>A shared party playlist</b>\n"
                "Write a song name or send a link (Spotify, YouTube, Apple Music…):\n"
                "<i>add Despacito</i>\n"
                "Changed your mind? <i>remove my last song</i>\n"
                "Tap 🎵 Music for the playlist link (in parties where the host connected "
                "Spotify).\n"
                "\n"
                "💰 <b>Clearer debts</b>\n"
                "Tap 💰 Debts: every expense, what was already paid back, and who pays whom — "
                "straight from the books.\n"
                "\n"
                "⏰ <b>Reminders</b>\n"
                "• The day before the party: what you're bringing and what's still open\n"
                "• The day after: a nudge to write down what you paid\n"
                "• 3 days after: your own settle-up\n"
                "\n"
                "✅ <b>One tap for several expenses</b>\n"
                "<i>steaks 120 and cheese 80, split with everyone</i> — one ✅ Confirm for both.\n"
                "\n"
                "❓ <b>Better help</b>\n"
                "Tap ❓ Help for everything, with examples.\n"
                "\n"
                "<i>See this again any time: /whatsnew</i>"
            ),
            "he": (
                "🎉 <b>EventerBot 0.2.0 — מה חדש</b>\n"
                "\n"
                "🎵 <b>פלייליסט משותף למסיבה</b>\n"
                "כתבו שם של שיר או שלחו קישור (ספוטיפיי, יוטיוב, Apple Music…):\n"
                "<i>תוסיף את Despacito</i>\n"
                "התחרטתם? <i>תוריד את השיר האחרון שלי</i>\n"
                "לחצו על 🎵 מוזיקה בשביל הקישור לפלייליסט (במסיבות שבהן המארח חיבר את "
                "ספוטיפיי).\n"
                "\n"
                "💰 <b>חובות ברורים יותר</b>\n"
                "לחצו על 💰 חובות: כל הוצאה, מה כבר הוחזר ומי משלם למי — ישר מהחשבונות.\n"
                "\n"
                "⏰ <b>תזכורות</b>\n"
                "• יום לפני המסיבה: מה אתם מביאים ומה עוד פתוח\n"
                "• יום אחרי: תזכורת לרשום מה שילמתם\n"
                "• 3 ימים אחרי: החשבון שלכם\n"
                "\n"
                "✅ <b>לחיצה אחת לכמה הוצאות</b>\n"
                "<i>סטייקים 120 וגבינה 80, לחלק בין כולם</i> — ✅ אישור אחד לשתיהן.\n"
                "\n"
                "❓ <b>עזרה טובה יותר</b>\n"
                "לחצו על ❓ עזרה בשביל הכול, עם דוגמאות.\n"
                "\n"
                "<i>כדי לראות את זה שוב: \u200e/whatsnew</i>"
            ),
            "ru": (
                "🎉 <b>EventerBot 0.2.0 — что нового</b>\n"
                "\n"
                "🎵 <b>Общий плейлист вечеринки</b>\n"
                "Напиши название песни или пришли ссылку (Spotify, YouTube, Apple Music…):\n"
                "<i>добавь Despacito</i>\n"
                "Передумал(а)? <i>убери мою последнюю песню</i>\n"
                "Нажми 🎵 Музыка, чтобы получить ссылку на плейлист (на вечеринках, где "
                "организатор подключил Spotify).\n"
                "\n"
                "💰 <b>Понятные долги</b>\n"
                "Нажми 💰 Долги: каждый расход, что уже вернули и кто кому платит — прямо из "
                "расчётов.\n"
                "\n"
                "⏰ <b>Напоминания</b>\n"
                "• За день до вечеринки: что ты приносишь и что ещё открыто\n"
                "• На следующий день: напоминание записать, за что ты платил(а)\n"
                "• Через 3 дня: твой расчёт\n"
                "\n"
                "✅ <b>Одно нажатие для нескольких расходов</b>\n"
                "<i>стейки 120 и сыр 80, делим на всех</i> — одно ✅ Подтвердить для обоих.\n"
                "\n"
                "❓ <b>Помощь стала лучше</b>\n"
                "Нажми ❓ Помощь — там всё, с примерами.\n"
                "\n"
                "<i>Увидеть это снова: /whatsnew</i>"
            ),
        },
        hosts={
            "en": (
                "👑 <b>For hosts</b>\n"
                "• /newevent (☰ Menu): create an event step by step\n"
                "• /invite: a fresh invite link with a 📤 Share button\n"
                "• A few days before the party: a short digest of what nobody brings yet and who "
                "hasn't picked anything"
            ),
            "he": (
                "👑 <b>למארחים</b>\n"
                "• \u200e/newevent (תפריט ☰): ליצור אירוע שלב אחרי שלב\n"
                "• \u200e/invite: קישור הזמנה חדש עם כפתור 📤 שיתוף\n"
                "• כמה ימים לפני המסיבה: סיכום קצר — מה עוד אף אחד לא מביא ומי עוד לא בחר מה להביא"
            ),
            "ru": (
                "👑 <b>Организатору</b>\n"
                "• /newevent (меню ☰): создать событие по шагам\n"
                "• /invite: новая ссылка-приглашение с кнопкой 📤 Поделиться\n"
                "• За несколько дней до вечеринки: короткая сводка — что ещё никто не приносит и "
                "кто ещё ничего не выбрал"
            ),
        },
    ),
)


def newest() -> Release:
    return RELEASES[-1]


def last_notes() -> Release:
    """The newest release WITH notes (what /whatsnew shows after a quiet fix)."""
    return next(release for release in reversed(RELEASES) if release.notify)


def notes(release: Release, lang: Lang, *, host: bool) -> str:
    """The release's notes in `lang`, with the hosts' part for a host. Every line starts with
    the language's direction mark (review: "🎉 EventerBot 0.2.0 – מה חדש" begins with Latin
    letters and read left to right; the LRM before "/newevent" then only keeps it whole)."""
    text = release.everyone[lang]
    extra = release.hosts.get(lang) if host else None
    return marked(f"{text}\n\n{extra}" if extra else text, lang)
