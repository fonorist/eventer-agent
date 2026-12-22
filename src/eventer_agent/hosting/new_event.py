"""🎉 New event, step by step (B4g, George 2026-12-22): what -> when -> what time -> where
-> budget -> Create. Every step but the date can be skipped (eventer-mcp needs a date).

Quick answers are inline buttons whose data is "ev:<step>:<value>"; anything typed while a
draft is open is the answer to its current step. The draft lives in the database (a restart
mid-way keeps it) and is dropped when the event is made, cancelled, or left for
DRAFT_MINUTES. Pure steps here; front.py runs them and calls eventer-mcp."""

import re
from dataclasses import dataclass, replace
from datetime import date, timedelta

from sqlalchemy import Engine, delete
from sqlmodel import Session, col

from eventer_agent.agent.texts import TEXTS, Lang, known_lang
from eventer_agent.db import EventDraft, run_in_session, utcnow

TAP = "ev"  # inline button data: ev:<step>:<value>
STEPS = ("title", "date", "time", "place", "budget", "confirm")
SKIP, CANCEL, CREATE, HOME = "-", "x", "ok", "home"
DRAFT_MINUTES = 30
MAX_TITLE, MAX_PLACE = 80, 120
TIMES = ("18:00", "19:00", "20:00", "21:00")
BUDGETS = ("500", "1000", "2000")
MAX_BUDGET = 1_000_000

Choices = tuple[tuple[tuple[str, str], ...], ...]  # rows of (label, callback data)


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
    choices: Choices


class DbDrafts:
    """One draft per chat (EventDraft)."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    async def get(self, chat_id: int) -> Draft | None:
        """The chat's open draft; None if there's none or it was left too long ago."""

        def work(session: Session) -> Draft | None:
            row = session.get(EventDraft, chat_id)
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

    async def drop(self, chat_id: int) -> None:
        def work(session: Session) -> None:
            session.exec(delete(EventDraft).where(col(EventDraft.chat_id) == chat_id))
            session.commit()

        await run_in_session(self._engine, work)

    async def forget(self, user_id: int) -> None:
        """/forget: a private chat's id is the person's id."""
        await self.drop(user_id)


def start(chat_id: int, user_id: int, lang: Lang) -> Draft:
    return Draft(chat_id=chat_id, user_id=user_id, step="title", lang=lang)


def question(draft: Draft, today: date) -> Question:
    """The current step's question and its quick buttons (+ Skip where allowed, + Cancel)."""
    texts = TEXTS[draft.lang]

    def tap(value: str) -> str:
        return f"{TAP}:{draft.step}:{value}"

    skip = ((texts.ev_skip, tap(SKIP)),)
    cancel = ((texts.ev_cancel, tap(CANCEL)),)
    match draft.step:
        case "title":
            presets = tuple((label, tap(str(n))) for n, label in enumerate(texts.ev_presets))
            return Question(texts.ev_ask_title, (presets, skip + cancel))
        case "date":
            days = tuple(
                (label, tap(day.isoformat())) for label, day in date_choices(today, draft.lang)
            )
            return Question(texts.ev_ask_date, (days[:3], days[3:], cancel))
        case "time":
            hours = tuple((hour, tap(hour)) for hour in TIMES)
            return Question(texts.ev_ask_time, (hours, skip + cancel))
        case "place":
            return Question(texts.ev_ask_place, (((texts.ev_at_home, tap(HOME)),), skip + cancel))
        case "budget":
            amounts = tuple((f"₪{int(a):,}", tap(a)) for a in BUDGETS)
            return Question(texts.ev_ask_budget, (amounts, skip + cancel))
        case _:  # confirm
            create = ((texts.ev_create, tap(CREATE)),)
            return Question(texts.ev_confirm.format(summary=summary(draft)), (create + cancel,))


def date_choices(today: date, lang: Lang) -> list[tuple[str, date]]:
    """Today, tomorrow, the coming Friday and Saturday, and Dec 31 - each date once."""
    texts = TEXTS[lang]

    def coming(weekday: int) -> date:
        return today + timedelta(days=(weekday - today.weekday()) % 7)

    named = [
        (texts.ev_today, today),
        (texts.ev_tomorrow, today + timedelta(days=1)),
        (texts.ev_weekdays[4], coming(4)),
        (texts.ev_weekdays[5], coming(5)),
        ("", date(today.year, 12, 31)),
    ]
    seen: set[date] = set()
    choices = []
    for name, day in named:
        if day in seen or day < today:
            continue
        seen.add(day)
        short = f"{day.day:02}.{day.month:02}"
        choices.append((f"{name} · {short}" if name else short, day))
    return choices


def answer(draft: Draft, value: str, today: date, *, tapped: bool) -> Draft | str:
    """The draft with this step answered and the next step set, or the TEXTS key of the
    problem (asked again). `value`: a button's value (`tapped`) or what was typed."""
    texts = TEXTS[draft.lang]
    value = " ".join(value.split())
    skipped = tapped and value == SKIP
    match draft.step:
        case "title":
            if skipped:
                return _next(draft, title=texts.ev_default_title)
            if tapped and value.isdecimal() and int(value) < len(texts.ev_presets):
                return _next(draft, title=_without_emoji(texts.ev_presets[int(value)]))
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
            if tapped and value == HOME:
                return _next(draft, place=_without_emoji(texts.ev_at_home))
            if not value or len(value) > MAX_PLACE:
                return "ev_too_long"
            return _next(draft, place=value)
        case "budget":
            if skipped:
                return _next(draft)
            amount = _budget_of(value)
            return _next(draft, budget=amount) if amount else "ev_bad_budget"
        case _:  # confirm: only the buttons answer it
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
