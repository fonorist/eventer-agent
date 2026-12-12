"""The bot's own fixed messages (errors, "already done", "not open yet") in the person's
language. Claude answers in whatever language the person writes; these messages don't go
through Claude, so the bot picks the language itself (`lang_of`): from the letters of the
message when it can tell (that's the language Claude answers in), else from the Telegram
app's language. The app language alone isn't enough: many Russian speakers in Israel run
Telegram in Hebrew or English, and a Russian answer with a Hebrew note would be odd.

Guests write Hebrew, Russian or English. Anything else gets English.
Hebrew uses plural verbs ("נסו") so a message doesn't have to guess the reader's gender.
"""

from dataclasses import dataclass
from typing import Literal

Lang = Literal["en", "he", "ru"]


def _script_of(text: str) -> Lang | None:
    """The language of the text's letters, or None (emoji, digits, empty).

    Hebrew and Russian messages are full of Latin words (Coca-Cola, links), but English
    messages almost never contain Hebrew or Cyrillic letters. So any Hebrew or Cyrillic
    letter means he or ru (whichever has more); English only when there are neither."""
    hebrew = sum("\u0590" <= char <= "\u05ff" for char in text)
    cyrillic = sum("\u0400" <= char <= "\u04ff" for char in text)
    if hebrew or cyrillic:
        return "he" if hebrew >= cyrillic else "ru"
    if any(char.isascii() and char.isalpha() for char in text):
        return "en"
    return None


def lang_of(language_code: str | None, text: str | None = None) -> Lang:
    """The language for the bot's own messages: the script of `text` if it has letters,
    else Telegram's IETF app language ("he", "ru", "en-US"...), else English."""
    if text and (by_letters := _script_of(text)):
        return by_letters
    code = (language_code or "").lower().split("-")[0]
    if code in ("he", "iw"):  # "iw" = the old code for Hebrew, still sent by some clients
        return "he"
    if code == "ru":
        return "ru"
    return "en"


@dataclass(frozen=True)
class Texts:
    not_open: str  # {user_id}
    ai_trouble: str
    planner_trouble: str
    too_slow: str
    our_bug: str
    already_done: str  # {done}
    maybe_done: str  # {doing}
    empty: str  # Claude gave no text at all
    reset_done: str


EN = Texts(
    not_open=(
        "Hi! I'm not open to guests yet - I'm still being built. (Your Telegram id is {user_id}.)"
    ),
    ai_trouble=(
        "Sorry, I can't think right now (the AI service had a problem). Try again in a minute."
    ),
    planner_trouble=(
        "Sorry, I can't reach the event planner right now (it may be waking up). "
        "Try again in a minute."
    ),
    too_slow="Sorry, that took too long and I stopped. Try again in a minute.",
    our_bug="Sorry, something went wrong on my side. Try again, or say it differently.",
    already_done=(
        "Before that, I had already done this: {done}. "
        "Please check before asking again, so nothing is done twice."
    ),
    maybe_done=(
        "I was in the middle of this when it stopped, so it may have happened: {doing}. "
        "Please check before asking again."
    ),
    empty="Sorry, I have no answer for that. Could you say it differently?",
    reset_done="Done - I've forgotten our recent conversation.",
)

HE = Texts(
    not_open="היי! אני עדיין לא פתוח לאורחים - עדיין בונים אותי. (מספר הטלגרם שלך: {user_id}.)",
    ai_trouble="סליחה, אני לא מצליח לחשוב כרגע (הייתה תקלה בשירות ה-AI). נסו שוב בעוד דקה.",
    planner_trouble=(
        "סליחה, אין לי גישה למתכנן האירועים כרגע (אולי הוא עוד מתעורר). נסו שוב בעוד דקה."
    ),
    too_slow="סליחה, זה לקח יותר מדי זמן ועצרתי. נסו שוב בעוד דקה.",
    our_bug="סליחה, משהו השתבש אצלי. נסו שוב, או נסחו את זה אחרת.",
    already_done=(
        "לפני זה כבר הספקתי לעשות: {done}. "
        "כדאי לבדוק לפני שמבקשים שוב, כדי ששום דבר לא ייעשה פעמיים."
    ),
    maybe_done=(
        "הייתי באמצע הפעולה הזו כשהכול נעצר, אז ייתכן שהיא בוצעה: {doing}. "
        "כדאי לבדוק לפני שמבקשים שוב."
    ),
    empty="סליחה, אין לי תשובה לזה. אפשר לנסח את זה אחרת?",
    reset_done="בוצע - שכחתי את השיחה האחרונה שלנו.",
)

RU = Texts(
    not_open=(
        "Привет! Я пока не открыт для гостей - меня ещё собирают. (Твой Telegram id: {user_id}.)"
    ),
    ai_trouble=(
        "Извини, я сейчас не могу думать (сбой у AI-сервиса). Попробуй ещё раз через минуту."
    ),
    planner_trouble=(
        "Извини, не могу достучаться до планировщика (возможно, он ещё просыпается). "
        "Попробуй ещё раз через минуту."
    ),
    too_slow=(
        "Извини, это заняло слишком много времени, и я остановился. Попробуй ещё раз через минуту."
    ),
    our_bug="Извини, у меня что-то сломалось. Попробуй ещё раз или скажи по-другому.",
    already_done=(
        "До этого я уже успел сделать: {done}. "
        "Проверь, прежде чем просить снова, чтобы ничего не сделать дважды."
    ),
    maybe_done=(
        "Я как раз делал это, когда всё остановилось, так что это могло выполниться: {doing}. "
        "Проверь, прежде чем просить снова."
    ),
    empty="Извини, мне нечего на это ответить. Можешь сказать по-другому?",
    reset_done="Готово - я забыл наш недавний разговор.",
)

TEXTS: dict[Lang, Texts] = {"en": EN, "he": HE, "ru": RU}

# Tools that change data, in plain words (for "I had already done this: ..."). Read-only
# tools are never shown. A test checks every changing tool of the real server is here.
TOOL_WORDS: dict[str, dict[Lang, str]] = {
    "add_expense": {"en": "add an expense", "he": "הוספת הוצאה", "ru": "добавить расход"},
    "add_item": {"en": "add an item", "he": "הוספת פריט", "ru": "добавить пункт"},
    "claim_item": {"en": "take an item", "he": "לקיחת פריט", "ru": "взять пункт"},
    "create_event": {"en": "create the event", "he": "יצירת האירוע", "ru": "создать событие"},
    "create_invite": {
        "en": "create an invite",
        "he": "יצירת הזמנה",
        "ru": "создать приглашение",
    },
    "delete_expense": {"en": "delete an expense", "he": "מחיקת הוצאה", "ru": "удалить расход"},
    "delete_item": {"en": "delete an item", "he": "מחיקת פריט", "ru": "удалить пункт"},
    "delete_payment": {"en": "delete a payment", "he": "מחיקת תשלום", "ru": "удалить платёж"},
    "join_event": {
        "en": "join the event",
        "he": "הצטרפות לאירוע",
        "ru": "присоединиться к событию",
    },
    "mark_item_done": {
        "en": "mark an item done",
        "he": "סימון פריט כבוצע",
        "ru": "отметить пункт выполненным",
    },
    "record_payment": {"en": "record a payment", "he": "רישום תשלום", "ru": "записать платёж"},
    "remove_guest": {"en": "remove a guest", "he": "הסרת אורח", "ru": "удалить гостя"},
    "reopen_item": {
        "en": "reopen an item",
        "he": "פתיחה מחדש של פריט",
        "ru": "снова открыть пункт",
    },
    "santa_draw": {
        "en": "the Secret Santa draw",
        "he": "הגרלת הסנטה הסודי",
        "ru": "жеребьёвка Тайного Санты",
    },
    "santa_reset": {
        "en": "reset the Secret Santa",
        "he": "איפוס הסנטה הסודי",
        "ru": "сбросить Тайного Санту",
    },
    "santa_setup": {
        "en": "set up the Secret Santa",
        "he": "הגדרת הסנטה הסודי",
        "ru": "настроить Тайного Санту",
    },
    "set_santa_participation": {
        "en": "change Secret Santa participation",
        "he": "שינוי השתתפות בסנטה הסודי",
        "ru": "изменить участие в Тайном Санте",
    },
    "set_santa_wishlist": {
        "en": "save a wishlist",
        "he": "שמירת רשימת משאלות",
        "ru": "сохранить список желаний",
    },
    "update_event": {"en": "change the event", "he": "עדכון האירוע", "ru": "изменить событие"},
    "update_expense": {"en": "change an expense", "he": "עדכון הוצאה", "ru": "изменить расход"},
    "update_item": {"en": "change an item", "he": "עדכון פריט", "ru": "изменить пункт"},
    "update_my_membership": {
        "en": "change your guest details",
        "he": "עדכון הפרטים שלך כאורח",
        "ru": "изменить твои данные гостя",
    },
}


def tool_words(name: str, lang: Lang) -> str:
    """A tool in plain words; a tool the bot doesn't know yet falls back to its name."""
    words = TOOL_WORDS.get(name)
    return words[lang] if words else name.replace("_", " ")


def readable(tool_names: list[str], lang: Lang) -> str:
    """create_event, add_item, add_item -> "create the event, add an item (×2)" """
    counts: dict[str, int] = {}
    for name in tool_names:
        counts[name] = counts.get(name, 0) + 1
    parts = [tool_words(name, lang) + (f" (×{n})" if n > 1 else "") for name, n in counts.items()]
    return ", ".join(parts)
