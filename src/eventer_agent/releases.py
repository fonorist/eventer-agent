"""Versions and their patch notes (George, 2026-12-23: "all changes from now we deploy with
versions"). Each deploy of a block of changes bumps `__version__` (and pyproject.toml) and
adds a Release here, newest LAST. After the deploy the bot sends the newest release's notes
by itself to everyone in an event (announce.py), in their language, once; hosts also get the
hosts' part. A release with notify=False (a fix nobody needs to hear about) sends nothing.
/whatsnew shows the newest notes again. A test fails if the current version has no Release,
or a notifying one lacks a language - so a deploy can't forget its notes."""

from dataclasses import dataclass

from eventer_agent.agent.texts import Lang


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
                "🎉 EventerBot 0.2.0 – what's new\n"
                "• 🎵 A shared party playlist. Write a song name or send a link (Spotify, "
                'YouTube, Apple Music…), e.g. "add Despacito". To take your song out: "remove '
                'my last song". Tap 🎵 Music for the playlist link.\n'
                "• 💰 Debts now shows every expense, what was already paid back, and who pays "
                "whom, straight from the books.\n"
                "• ⏰ Reminders: the day before the party, what you're bringing and what's "
                "still open; the day after, a nudge to write down what you paid; 3 days after, "
                "your own settle-up.\n"
                "• Several expenses in one message are confirmed with one tap.\n"
                "• ❓ Help now explains everything, with examples.\n\n"
                "Send /whatsnew any time to see this again."
            ),
            "he": (
                "🎉 EventerBot 0.2.0 – מה חדש\n"
                "• 🎵 פלייליסט משותף למסיבה. כתבו שם של שיר או שלחו קישור (ספוטיפיי, יוטיוב, "
                'Apple Music…), למשל "תוסיף את Despacito". כדי להוריד את השיר שלכם: "תוריד '
                'את השיר האחרון שלי". לחצו על 🎵 מוזיקה בשביל הקישור לפלייליסט.\n'
                "• 💰 חובות מראה עכשיו כל הוצאה, מה כבר הוחזר ומי משלם למי – ישר מהחשבונות.\n"
                "• ⏰ תזכורות: יום לפני המסיבה – מה אתם מביאים ומה עוד פתוח; יום אחרי – תזכורת "
                "לרשום מה שילמתם; 3 ימים אחרי – החשבון שלכם.\n"
                "• כמה הוצאות בהודעה אחת מאושרות בלחיצה אחת.\n"
                "• ❓ עזרה מסבירה עכשיו הכול, עם דוגמאות.\n\n"
                "שלחו \u200e/whatsnew מתי שתרצו כדי לראות את זה שוב."
            ),
            "ru": (
                "🎉 EventerBot 0.2.0 – что нового\n"
                "• 🎵 Общий плейлист вечеринки. Напиши название песни или пришли ссылку "
                "(Spotify, YouTube, Apple Music…), например «добавь Despacito». Чтобы убрать "
                "свою песню: «убери мою последнюю песню». Нажми 🎵 Музыка, чтобы получить "
                "ссылку на плейлист.\n"
                "• 💰 Долги теперь показывают каждый расход, что уже вернули и кто кому платит "
                "– прямо из расчётов.\n"
                "• ⏰ Напоминания: за день до вечеринки – что ты приносишь и что ещё открыто; "
                "на следующий день – напоминание записать, за что ты платил(а); через 3 дня – "
                "твой расчёт.\n"
                "• Несколько расходов в одном сообщении подтверждаются одним нажатием.\n"
                "• ❓ Помощь теперь объясняет всё, с примерами.\n\n"
                "Отправь /whatsnew в любой момент, чтобы увидеть это снова."
            ),
        },
        hosts={
            "en": (
                "For hosts:\n"
                "• /newevent (in the ☰ Menu): create an event step by step.\n"
                "• /invite: a fresh invite link with a 📤 Share button.\n"
                "• A few days before the party: a short digest of what nobody brings yet and "
                "who hasn't picked anything."
            ),
            "he": (
                "למארחים:\n"
                "• \u200e/newevent (בתפריט ☰): ליצור אירוע שלב אחרי שלב.\n"
                "• \u200e/invite: קישור הזמנה חדש עם כפתור 📤 שיתוף.\n"
                "• כמה ימים לפני המסיבה: סיכום קצר – מה עוד אף אחד לא מביא ומי עוד לא בחר מה "
                "להביא."
            ),
            "ru": (
                "Организатору:\n"
                "• /newevent (в меню ☰): создать событие по шагам.\n"
                "• /invite: новая ссылка-приглашение с кнопкой 📤 Поделиться.\n"
                "• За несколько дней до вечеринки: короткая сводка – что ещё никто не "
                "приносит и кто ещё ничего не выбрал."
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
    text = release.everyone[lang]
    extra = release.hosts.get(lang) if host else None
    return f"{text}\n\n{extra}" if extra else text
