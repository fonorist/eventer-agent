"""🎉 New event, step by step (B4g, George 2026-12-22): what -> when -> what time -> where
-> budget -> Create. Every step but the date can be skipped (eventer-mcp needs a date).

Started with /newevent (☰ Menu). Each step is typed into the normal input field, which shows
a grey example; the keyboard under it holds only that step's quick answers (🎄 / 🏠), ⏭ Skip
and ✖️ Cancel - George: no ready-made dates, times or budgets ("weird"), an input instead.
Taps are plain messages, so every answer stays visible in the chat. The draft lives in the
database (a restart mid-way keeps it) and is dropped when the event is made, cancelled, or
left for DRAFT_MINUTES. Pure steps here; front.py runs them and calls eventer-mcp."""

import re
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import Literal

from sqlalchemy import Engine, delete
from sqlmodel import Session, col

from eventer_agent.agent.texts import TEXTS, Lang, Texts, known_lang
from eventer_agent.db import EventDraft, run_in_session, utcnow

STEPS = ("title", "date", "time", "place", "budget", "confirm")
DRAFT_MINUTES = 30
MAX_TITLE, MAX_PLACE = 80, 120
MAX_BUDGET = 1_000_000
# The steps' own buttons, in every language (a tap is the button's text as a message)
SKIP_LABELS = frozenset(texts.ev_skip for texts in TEXTS.values())
CANCEL_LABELS = frozenset(texts.ev_cancel for texts in TEXTS.values())
CREATE_LABELS = frozenset(texts.ev_create for texts in TEXTS.values())
HOME_LABELS = frozenset(texts.ev_at_home for texts in TEXTS.values())
PRESET_LABELS = frozenset(label for texts in TEXTS.values() for label in texts.ev_presets)
STEP_LABELS = SKIP_LABELS | CANCEL_LABELS | CREATE_LABELS | HOME_LABELS | PRESET_LABELS

Keyboard = tuple[tuple[str, ...], ...]  # rows of button texts under the input field


@dataclass(frozen=True)
class Draft:
    chat_id: int
    user_id: int
    step: str
    lang: Lang
    title: str | None = None
    date: str | None = None
    time: str | None = None
    place: str | None = None
    budget: str | None = None


@dataclass(frozen=True)
class Question:
    text: str
    keyboard: Keyboard
    hint: str | None  # the grey example in the empty input field


# What can be wrong with an answer (the step is asked again after it)
Problem = Literal[
    "ev_too_long", "ev_bad_date", "ev_past_date", "ev_bad_time", "ev_bad_budget", "ev_use_buttons"
]


def problem_text(draft: Draft, problem: Problem) -> str:
    """The problem in the draft's language (a match, not getattr: a typo fails pyright)."""
    texts: Texts = TEXTS[draft.lang]
    match problem:
        case "ev_too_long":
            longest = MAX_PLACE if draft.step == "place" else MAX_TITLE
            return texts.ev_too_long.format(max=longest)
        case "ev_bad_date":
            return texts.ev_bad_date
        case "ev_past_date":
            return texts.ev_past_date
        case "ev_bad_time":
            return texts.ev_bad_time
        case "ev_bad_budget":
            return texts.ev_bad_budget
        case "ev_use_buttons":
            return texts.ev_use_buttons


class DbDrafts:
    """One draft per person in a chat (EventDraft)."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    async def get(self, chat_id: int, user_id: int) -> Draft | None:
        """This person's open draft in this chat; None if there's none or it was left too
        long ago."""

        def work(session: Session) -> Draft | None:
            row = session.get(EventDraft, (chat_id, user_id))
            if row is None or row.updated_at < utcnow() - timedelta(minutes=DRAFT_MINUTES):
                return None
            return Draft(
                chat_id=row.chat_id,
                user_id=row.telegram_user_id,
                step=row.step,
                lang=known_lang(row.lang),
                title=row.title,
                date=row.date,
                time=row.time,
                place=row.place,
                budget=row.budget,
            )

        return await run_in_session(self._engine, work)

    async def save(self, draft: Draft) -> None:
        def work(session: Session) -> None:
            session.merge(
                EventDraft(
                    chat_id=draft.chat_id,
                    telegram_user_id=draft.user_id,
                    step=draft.step,
                    lang=draft.lang,
                    title=draft.title,
                    date=draft.date,
                    time=draft.time,
                    place=draft.place,
                    budget=draft.budget,
                    updated_at=utcnow(),
                )
            )
            session.commit()

        await run_in_session(self._engine, work)

    async def drop(self, chat_id: int, user_id: int) -> None:
        def work(session: Session) -> None:
            session.exec(
                delete(EventDraft).where(
                    col(EventDraft.chat_id) == chat_id, col(EventDraft.telegram_user_id) == user_id
                )
            )
            session.commit()

        await run_in_session(self._engine, work)

    async def forget(self, user_id: int) -> None:
        """/forget: every draft of theirs, in any chat."""

        def work(session: Session) -> None:
            session.exec(delete(EventDraft).where(col(EventDraft.telegram_user_id) == user_id))
            session.commit()

        await run_in_session(self._engine, work)


def start(chat_id: int, user_id: int, lang: Lang) -> Draft:
    return Draft(chat_id=chat_id, user_id=user_id, step="title", lang=lang)


def question(draft: Draft) -> Question:
    """The current step's question, its keyboard (quick answers, Skip where allowed,
    Cancel) and the grey example for typing."""
    texts = TEXTS[draft.lang]
    skip_cancel = (texts.ev_skip, texts.ev_cancel)
    match draft.step:
        case "title":
            return Question(
                texts.ev_ask_title, (texts.ev_presets, skip_cancel), texts.ev_hint_title
            )
        case "date":
            return Question(texts.ev_ask_date, ((texts.ev_cancel,),), texts.ev_hint_date)
        case "time":
            return Question(texts.ev_ask_time, (skip_cancel,), texts.ev_hint_time)
        case "place":
            return Question(
                texts.ev_ask_place, ((texts.ev_at_home,), skip_cancel), texts.ev_hint_place
            )
        case "budget":
            return Question(texts.ev_ask_budget, (skip_cancel,), texts.ev_hint_budget)
        case _:  # confirm
            return Question(
                texts.ev_confirm.format(summary=summary(draft)),
                ((texts.ev_create, texts.ev_cancel),),
                None,
            )


def answer(draft: Draft, value: str, today: date) -> Draft | Problem:
    """The draft with this step answered and the next step set, or the TEXTS key of the
    problem (asked again). `value`: what was typed or tapped (a button sends its text).
    ✖️ Cancel and ✅ Create are the caller's (front.py)."""
    texts = TEXTS[draft.lang]
    value = " ".join(value.split())
    skipped = value in SKIP_LABELS
    match draft.step:
        case "title":
            if skipped:
                return _next(draft, title=texts.ev_default_title)
            if value in PRESET_LABELS:
                return _next(draft, title=_without_emoji(value))
            if not value or len(value) > MAX_TITLE:
                return "ev_too_long"
            return _next(draft, title=value)
        case "date":
            day = _date_of(value, today)
            if day is None:
                return "ev_bad_date"
            if day < today:
                return "ev_past_date"
            return _next(draft, date=day.isoformat())
        case "time":
            if skipped:
                return _next(draft)
            hour = _time_of(value)
            return _next(draft, time=hour) if hour else "ev_bad_time"
        case "place":
            if skipped:
                return _next(draft)
            if value in HOME_LABELS:
                return _next(draft, place=_without_emoji(texts.ev_at_home))
            if not value or len(value) > MAX_PLACE:
                return "ev_too_long"
            return _next(draft, place=value)
        case "budget":
            if skipped:
                return _next(draft)
            amount = _budget_of(value)
            return _next(draft, budget=amount) if amount else "ev_bad_budget"
        case _:  # confirm: only ✅ Create / ✖️ Cancel answer it
            return "ev_use_buttons"


def summary(draft: Draft) -> str:
    lines = [f"🎉 {draft.title}"]
    if draft.date:
        day = date.fromisoformat(draft.date)
        weekday = TEXTS[draft.lang].ev_weekdays[day.weekday()]
        lines.append(f"📅 {weekday} {day.day:02}.{day.month:02}.{day.year}")
    if draft.time:
        lines.append(f"🕗 {draft.time}")
    if draft.place:
        lines.append(f"📍 {draft.place}")
    if draft.budget:
        lines.append(f"💵 ₪{int(draft.budget):,}")
    return "\n".join(lines)


def create_arguments(draft: Draft) -> dict[str, object]:
    """create_event's arguments (the time goes into the notes: eventer-mcp has no time)."""
    args: dict[str, object] = {
        "title": draft.title or TEXTS[draft.lang].ev_default_title,
        "date": draft.date or "",
    }
    if draft.place:
        args["location"] = draft.place
    if draft.budget:
        args["budget"] = draft.budget
    if draft.time:
        args["notes"] = TEXTS[draft.lang].ev_starts_at.format(time=draft.time)
    return args


def _next(draft: Draft, **answered: str) -> Draft:
    step = STEPS[STEPS.index(draft.step) + 1]
    return replace(draft, step=step, **answered)


EMOJI = re.compile(r"^[^\w\s]+\s*")


def _without_emoji(label: str) -> str:
    """ "🎄 New Year party" -> "New Year party" (the button's emoji isn't the title)."""
    return EMOJI.sub("", label).strip() or label


DATE_DMY = re.compile(r"^(\d{1,2})[./-](\d{1,2})(?:[./-](\d{2}|\d{4}))?$")
DATE_ISO = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$")


def _date_of(value: str, today: date) -> date | None:
    """31.12 / 31/12 / 31.12.26 / 31.12.2026 / 2026-12-31 (day first, as in Israel). Without
    a year: this year, or next year if that day has passed."""
    try:
        if iso := DATE_ISO.match(value):
            return date(int(iso[1]), int(iso[2]), int(iso[3]))
        dmy = DATE_DMY.match(value)
        if dmy is None:
            return None
        day, month = int(dmy[1]), int(dmy[2])
        if dmy[3] is None:
            found = date(today.year, month, day)
            return found if found >= today else date(today.year + 1, month, day)
        year = int(dmy[3])
        return date(year + 2000 if year < 100 else year, month, day)
    except ValueError:  # 31.02
        return None


TIME = re.compile(r"^(\d{1,2})(?:[:.](\d{2}))?$")


def _time_of(value: str) -> str | None:
    found = TIME.match(value)
    if found is None:
        return None
    hour, minute = int(found[1]), int(found[2] or 0)
    if hour > 23 or minute > 59:
        return None
    return f"{hour:02}:{minute:02}"


def _budget_of(value: str) -> str | None:
    digits = value.replace("₪", "").replace(",", "").replace(" ", "").strip()
    if not digits.isdecimal() or not 0 < int(digits) <= MAX_BUDGET:
        return None
    return str(int(digits))
