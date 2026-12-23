"""The front desk: what each message from a person means, before Claude sees anything.

Signing up, step by step (the steps live in the Signup row, so a restart or a pause of
an hour loses nothing):

    1. /start <code> (invite link t.me/<bot>?start=<code>), or /start for the owner
    2. the name the others see - the Telegram-name button, or a typed name confirmed with
       "Yes" (it's set once: "hi" must not become a name by accident)
    3. an eventer user is created (admin endpoint) and kept with the sign-up
    4. join_event with its token. Only a JOINED person gets an account (Person) - a
       made-up code gets nothing, so strangers never reach Claude or the API credit.
       Refused: the sign-up waits for a new link, keeping its eventer user (retries never
       pile up eventer users). Failed (server asleep): the next message tries again.
    The owner (OWNER_TELEGRAM_ID) skips step 4: the owner signs up to create the event.

A code typed or pasted into the chat (instead of opening the link) counts as step 1 too.

Then: /start <code> with an account joins that event at once; text goes to the
conversation (Claude); /forget asks, then deletes the account and their messages.

Joining calls join_event directly - deterministic, no Claude call - and the welcome (which
asks about food) is saved in the history, so Claude understands "I'm vegetarian" next.
Every failure becomes a short message in the person's language; logs get ids and error
types only, never names, codes, tokens or message text.
"""

import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import date
from typing import Literal
from urllib.parse import quote, urlencode
from weakref import WeakValueDictionary

import anyio

from eventer_agent.accounts import Contact, DbAccounts, PendingSignup
from eventer_agent.actions import DbActions, Outcome, TakenCall
from eventer_agent.agent.confirm_text import call_line, confirm_line, grouped
from eventer_agent.agent.conversation import (
    ANSWER_TIMEOUT_SECONDS,
    Account,
    Conversation,
    Incoming,
)
from eventer_agent.agent.errors import failure_message, where
from eventer_agent.agent.history import History, NewTurn
from eventer_agent.agent.loop import Progress, Proposal
from eventer_agent.agent.prompts import UNNAMED, clean_name, today_in_israel, user_turn
from eventer_agent.agent.texts import MENU_LABELS, TEXTS, Lang
from eventer_agent.gateway.admin import AdminClient, AdminError
from eventer_agent.gateway.mcp_client import McpGateway, ToolOutcome
from eventer_agent.hosting import new_event
from eventer_agent.hosting.desk import CREATE_SECONDS, HostDesk
from eventer_agent.hosting.new_event import DbDrafts, Draft, Keyboard, Problem
from eventer_agent.music.connect import AGAIN_WORDS, SpotifyConnect
from eventer_agent.notices import (
    GUESTS_LOOKUP,
    Notice,
    Tell,
    host_tells,
    santa_tells,
    who_to_tell,
)
from eventer_agent.releases import last_notes, notes
from eventer_agent.usage import DAILY_MESSAGE_LIMIT, DbUsage

# Writing things down after the fact (cost, tap notes, outcomes): the reply waits for it.
BOOKKEEPING_SECONDS = 10
# 💰 in every language: answered by the bot itself (B4g)
MONEY_LABELS = frozenset(texts.menu_money for texts in TEXTS.values())
INVITE_TAP = "inv"  # inline button data: inv:<event id>

log = logging.getLogger(__name__)

DISPLAY_NAME_MAX = 40  # eventer-mcp allows 60; 40 reads well in guest lists and chats
DISPLAY_NAME_MAX_WORDS = 4  # more is a sentence ("Create a party on..."), not a name
FORGET_BUTTON_SECONDS = 10 * 60  # a "Yes, delete" button older than this does nothing
# So a tap made within the 10 minutes still counts after waiting in its chat's line behind
# one running answer (bot/updates.py): the button really expires after 10 min + this.
FORGET_TAP_GRACE = ANSWER_TIMEOUT_SECONDS
# eventer-mcp invite codes are 8 letters/digits; Telegram's /start payload allows
# A-Z a-z 0-9 _ - up to 64. Anything else isn't a code of ours.
INVITE_CODE = re.compile(r"[A-Za-z0-9]{4,32}")
# An invite code inside a message: 8 characters from eventer-mcp's alphabet (capitals and
# digits without I, O, 0, 1 - so most capitalised words don't match), as printed by the
# bot; "Y2SX-25KC" too, anywhere in a message. "Y2SX 25KC" (with a space) only as the whole
# message: inside a sentence two capital words would count ("BEST DAYS ahead"). Lowercase
# isn't accepted: too many ordinary words would count ("whatever"), and the prompt tells
# people to type it exactly as shown.
_HALF = "[A-HJ-NP-Z2-9]{4}"
TYPED_CODE = re.compile(rf"(?<![A-Za-z0-9-])({_HALF})-?({_HALF})(?![A-Za-z0-9-])")
SPACED_CODE = re.compile(rf"({_HALF}) ({_HALF})")
# What the history shows for a join: neutral, so the code isn't repeated to Claude forever.
JOIN_TURN_TEXT = "/start (opened an invite link)"

# "trouble": eventer-mcp failed inside the tool (database hiccup, race) - the code may be
# fine, so the invite is kept and the person told to try again.
JoinOutcome = Literal["joined", "already", "bad", "removed", "too_many", "trouble"]


@dataclass(frozen=True)
class Reply:
    """What to send back. Buttons are drawn by bot/handlers.py."""

    text: str
    suggest_name: str | None = None  # a one-tap keyboard button that sends this name
    remove_keyboard: bool = False  # the name keyboard is no longer needed
    # The menu buttons under the input field (they replace the name keyboard): shown to
    # people who can use the bot - after joining, on /start and /help
    menu: bool = False
    music: bool = False  # the menu has 🎵 (the bot has the music tools, S1)
    host: bool = False  # this person hosts an event: /newevent + /invite in their ☰ Menu (B4g)
    link_button: tuple[str, str] | None = None  # (label, https url): one tap opens it
    choices: tuple[tuple[tuple[str, str], ...], ...] = ()  # inline: rows of (label, data)
    # The text is Telegram HTML (only the bot's own texts: the patch notes) - never with
    # anything a person or Claude wrote in it
    html: bool = False
    # A keyboard under the input field instead of the menu (🎉 New event's steps): rows of
    # button texts, and the grey example shown in the empty input field
    keyboard: Keyboard = ()
    hint: str | None = None
    confirm_name: int | None = None  # "Yes" / "Change" buttons for proposal number N
    confirm_forget: int | None = None  # a "Yes, delete" button, asked at this unix time
    confirm_action: int | None = None  # Confirm / Cancel for this waiting action (actions.py)
    # Messages to OTHER people's private chats, sent after this reply (notices.py)
    notices: tuple[Notice, ...] = ()


@dataclass(frozen=True)
class Visitor:
    """Who wrote, from the Telegram update (never from the message text)."""

    chat_id: int
    user_id: int
    telegram_name: str
    lang: Lang  # texts.lang_of: the message's letters first, then the Telegram app language
    # The Telegram app language alone. Used while signing up: the message then is a NAME,
    # and "Nina" in Latin letters says nothing about the language Nina reads.
    app_lang: Lang = "en"


class Front:
    def __init__(
        self,
        *,
        accounts: DbAccounts,
        history: History,
        conversation: Conversation,
        admin: AdminClient,
        gateway: McpGateway,
        usage: DbUsage,
        actions: DbActions,
        owner_id: int | None,
        daily_limit: int = DAILY_MESSAGE_LIMIT,
        timeout: float = ANSWER_TIMEOUT_SECONDS,
        today: Callable[[], date] = today_in_israel,
        now: Callable[[], float] = time.time,
        spotify_connect: SpotifyConnect | None = None,
        music: bool = False,
        bot_username: str | None = None,
        drafts: DbDrafts | None = None,
    ) -> None:
        self._accounts = accounts
        self._history = history
        self._conversation = conversation
        self._admin = admin
        self._gateway = gateway
        self._usage = usage
        self._actions = actions
        self._owner_id = owner_id
        self._daily_limit = daily_limit
        self._timeout = timeout
        self._today = today
        self._now = now
        self._spotify_connect = spotify_connect  # /spotify's login (S1)
        self._music = music  # the music tools are on: 🎵 in the menu
        # Invite links t.me/<bot>?start=<code> in Claude's answers get a 📤 Share button
        self._bot_username = bot_username
        self._drafts = drafts  # /newevent's answers so far (B4g); None = no such command
        # /invite, 💰, making the event (hosting/desk.py); create_event's own limit stays
        # well inside this answer's, so a slow server is "it MAY be made", never "try again"
        self._host_desk = HostDesk(gateway, create_seconds=min(CREATE_SECONDS, timeout / 3))
        self._invite_link = (
            re.compile(rf"https://t\.me/{re.escape(bot_username)}\?start=([A-Za-z0-9_-]+)", re.I)
            if bot_username
            else None
        )
        # A lock lives while someone holds or waits for it; idle chats cost nothing.
        self._chat_locks: WeakValueDictionary[int, anyio.Lock] = WeakValueDictionary()
        # The language last saved per person (in this process): saves a write per message.
        self._langs: dict[int, Lang] = {}

    # --- entry points (bot/handlers.py) ---------------------------------------------------
    # Never two at once for the same chat: the sign-up steps read, change and write their row
    # without row locks (a "Yes" number, the eventer user, the account), and a conversation
    # reads the history it will add to. In production this lock is never contended -
    # bot/updates.py already keeps each chat in line - but it keeps the front desk correct
    # on its own (tests, B5's webhook). It does NOT keep the ORDER of a chat's updates
    # (handler code runs before it); only bot/updates.py does. Don't remove that one.
    # Accounts change only in PRIVATE chats, whose id is the person's id, so a
    # chat lock covers the account too - B3 (groups) needs a per-person lock as well.

    def _serial(self, chat_id: int) -> anyio.Lock:
        lock = self._chat_locks.get(chat_id)
        if lock is None:
            lock = anyio.Lock()
            self._chat_locks[chat_id] = lock
        return lock

    async def on_start(self, visitor: Visitor, payload: str | None) -> Reply:
        async with self._serial(visitor.chat_id):
            await self._drop_draft(visitor)  # the menu comes back: no step is asked any more
            return await self._with_host(visitor, await self._on_start(visitor, payload))

    async def on_text(self, visitor: Visitor, text: str) -> Reply:
        connect = self._spotify_connect
        if connect is not None and connect.local and connect.redirect_uri in text:
            # The dev bot's Spotify address pasted without /spotify (George, 2026-12-22):
            # it holds a one-time login code - never to Claude or the history.
            return await self.on_spotify(visitor, text)
        async with self._serial(visitor.chat_id):
            return await self._with_host(visitor, await self._on_text(visitor, text))

    async def on_choice(self, visitor: Visitor, data: str) -> Reply:
        """A tap on which event an invite is for ("inv:<event id>")."""
        async with self._serial(visitor.chat_id):
            return await self._with_host(visitor, await self._on_choice(visitor, data))

    async def on_new_event(self, visitor: Visitor) -> Reply:
        """/newevent: 🎉 the steps, answered by the bot itself (B4g)."""
        async with self._serial(visitor.chat_id):
            return await self._command(visitor, lambda _: self._new_event(visitor))

    async def on_whatsnew(self, visitor: Visitor) -> Reply:
        """/whatsnew: the newest patch notes; the hosts' part too for someone hosting."""
        async with self._serial(visitor.chat_id):  # reads the account (like /help)
            release = last_notes()
            host = await self._is_host(visitor)
            return Reply(notes(release, visitor.lang, host=host), html=True)

    async def on_invite(self, visitor: Visitor) -> Reply:
        """/invite: a fresh invite link with 📤 Share (B4g)."""
        async with self._serial(visitor.chat_id):
            return await self._command(
                visitor, lambda account: self._invite(visitor, account, None)
            )

    async def on_help(self, visitor: Visitor) -> Reply:
        """/help in a private chat: the help, with the menu buttons only for someone with an
        account - in the middle of signing up a button's text would be taken as the name,
        and without an account every button only says "open the invite link"."""
        async with self._serial(visitor.chat_id):
            texts = TEXTS[visitor.lang]
            try:
                with anyio.fail_after(self._timeout):
                    account = await self._accounts.account_for(visitor.user_id)
            except Exception as error:  # noqa: BLE001 - the help itself never fails
                log.warning("help without menu: error=%s at %s", type(error).__name__, where(error))
                return Reply(texts.help)
            if account is not None:
                await self._drop_draft(visitor)  # the menu comes back: no step is asked
            reply = Reply(texts.help, menu=account is not None, music=self._music)
            return await self._with_host(visitor, reply)

    async def on_name_confirmed(self, visitor: Visitor, proposal: int) -> Reply:
        async with self._serial(visitor.chat_id):
            reply = await self._on_name_confirmed(visitor, proposal)
            return await self._with_host(visitor, reply)

    async def on_name_change(self, visitor: Visitor) -> Reply:
        async with self._serial(visitor.chat_id):
            return await self._on_name_change(visitor)

    async def on_action(self, visitor: Visitor, action_id: int, *, confirm: bool) -> Reply:
        async with self._serial(visitor.chat_id):
            return await self._on_action(visitor, action_id, confirm=confirm)

    async def on_forget_confirmed(self, visitor: Visitor, asked_at: int) -> Reply:
        # In production the tap has already waited in its chat's line (bot/updates.py) when
        # it gets here, so its age includes that wait: the button counts for 10 minutes plus
        # FORGET_TAP_GRACE (one answer's time limit) - roughly 13 minutes, a bit more if the
        # answer ahead also waited for a free slot. Fine for a party; exact would mean
        # stamping each update when it joins the line.
        if self._now() - asked_at > FORGET_BUTTON_SECONDS + FORGET_TAP_GRACE:
            return self._text(visitor, "forget_expired")
        async with self._serial(visitor.chat_id):
            return await self._on_forget_confirmed(visitor)

    async def reset(self, chat_id: int) -> None:
        """/reset: Claude starts this chat over (the account stays)."""
        async with self._serial(chat_id):
            await self._reset(chat_id)

    # --- what each entry point does (always under its chat's lock) --------------------------

    async def _on_start(self, visitor: Visitor, payload: str | None) -> Reply:
        signing_up = replace(visitor, lang=visitor.app_lang)
        try:
            with anyio.fail_after(self._timeout):
                account = await self._accounts.account_for(visitor.user_id)
                if account is not None:
                    if payload is None:
                        return self._hello(visitor, account.display_name)
                    return await self._join_more(
                        visitor, account.token, account.display_name, payload
                    )
                signup = await self._accounts.signup_of(visitor.user_id)
                return await self._start(signing_up, signup, payload)
        except Exception as error:
            return self._failed("start", visitor, error)

    async def _on_text(self, visitor: Visitor, text: str) -> Reply:
        signing_up = replace(visitor, lang=visitor.app_lang)
        try:
            with anyio.fail_after(self._timeout):
                account = await self._accounts.account_for(visitor.user_id)
                if account is None:
                    signup = await self._accounts.signup_of(visitor.user_id)
                    # A code typed or pasted instead of opening the link - looked for only
                    # when there's no working invite yet. While a name is asked for, the
                    # text is the name: MARGARET looks like a code and must not replace a
                    # good invite.
                    code = invite_code_in(text) if _needs_an_invite(signup) else None
                    if code is not None:
                        return await self._start(signing_up, signup, code)
                    if signup is None:
                        if not self._is_owner(visitor):
                            return self._not_open(visitor)
                        await self._accounts.start_signup(visitor.user_id, None)
                        return self._ask_name(signing_up, "ask_name")
                    if signup.has_eventer_user:
                        if signup.invite_code is not None:  # the last join failed: try again
                            return await self._join_first(signing_up, signup)
                        return await self._without_invite(signing_up)
                    return await self._take_name(signing_up, text, signup)
                await self._remember_lang(visitor)
                own, menu_back = await self._own_button(visitor, account, text)
                if own is not None:  # answered by the bot itself: free, no Claude
                    return own
                # Has an account: counted BEFORE Claude is asked (usage.py). The owner pays
                # for the party and has no limit, but is counted too (the party's cost).
                cost_row = await self._usage.take(
                    user_id=visitor.user_id,
                    chat_id=visitor.chat_id,
                    lang=visitor.lang,
                    day=self._today(),
                    limit=None if self._is_owner(visitor) else self._daily_limit,
                )
                if cost_row is None:
                    log.info("daily limit reached: telegram_user=%s", visitor.user_id)
                    return self._text(visitor, "daily_limit", limit=str(self._daily_limit))
        except Exception as error:
            return self._failed("text", visitor, error)
        # The conversation has its own time limit and error handling.
        incoming = Incoming(
            chat_id=visitor.chat_id,
            user_id=visitor.user_id,
            text=text,
            lang=visitor.lang,
            waiting=await self._waiting(visitor),
        )
        progress = Progress()
        try:
            text = await self._conversation.reply_to(
                incoming,
                account,
                progress=progress,
                describe=lambda proposal: confirm_line(proposal, visitor.lang),
            )
        finally:
            await self._record_cost(cost_row, progress)
        if progress.proposal is None:
            share = self._share_button(text, progress.invite_codes, visitor.lang)
            if "create_event" in progress.changes:  # now a host: /newevent + /invite
                return Reply(text, link_button=share, menu=True, music=self._music, host=True)
            # A draft this message ended: its Skip / Cancel keyboard makes way for the menu
            return Reply(text, link_button=share, menu=menu_back, music=self._music)
        return await self._offer(visitor, text, progress.proposal, account.display_name)

    # --- the host's own buttons (B4g): answered by the bot, never by Claude -----------------

    async def _with_host(self, visitor: Visitor, reply: Reply) -> Reply:
        """A reply that brings the menu gets 🎉 + 🔗 when this person hosts an event."""
        if not reply.menu or reply.host:
            return reply
        return replace(reply, host=await self._is_host(visitor))

    async def _is_host(self, visitor: Visitor) -> bool:
        """The bot's owner, or anyone hosting an event (eventer-mcp says). Best effort: a
        failure only costs the two buttons this time."""
        if self._is_owner(visitor):
            return True
        try:
            with anyio.fail_after(BOOKKEEPING_SECONDS):
                account = await self._accounts.account_for(visitor.user_id)
                if account is None:
                    return False
                return bool(await self._host_desk.my_events(account.token, hosting=True))
        except Exception as error:
            log.warning("host not checked: error=%s at %s", type(error).__name__, where(error))
            return False

    async def _own_button(
        self, visitor: Visitor, account: Account, text: str
    ) -> tuple[Reply | None, bool]:
        """💰, and the answers to an open /newevent draft - or (None, menu back?): the
        message is for Claude, and True when it ended a draft (its reply brings the menu).
        A menu button, a command or a question ("who brings cola?") ends an open draft: a
        forgotten draft must not swallow the next message (review). A step's button with
        no draft open (expired, ended) gets the menu back, not Claude (review)."""
        label = text.strip()
        if label in MONEY_LABELS:
            await self._drop_draft(visitor)
            return await self._money(visitor, account), False
        drafts = self._drafts
        if drafts is None:
            return None, False
        draft = await drafts.get(visitor.chat_id, visitor.user_id)
        if draft is None:
            if label in new_event.STEP_LABELS:  # an old step keyboard is still on screen
                return Reply(
                    TEXTS[visitor.lang].ev_nothing_open, menu=True, music=self._music
                ), False
            return None, False
        if draft.step == "sent":  # its Create got no answer: the warning before anything
            return await self._step(visitor, account, drafts, draft, label), False
        if label.startswith("/") or label in MENU_LABELS or "?" in label:
            await drafts.drop(visitor.chat_id, visitor.user_id)
            return None, True
        return await self._step(visitor, account, drafts, draft, label), False

    async def _command(self, visitor: Visitor, run: Callable[[Account], Awaitable[Reply]]) -> Reply:
        """/newevent and /invite: someone with an account; never "something went wrong"
        without a reason."""
        try:
            with anyio.fail_after(self._timeout):
                account = await self._accounts.account_for(visitor.user_id)
                if account is None:
                    return self._not_open(visitor)
                return await run(account)
        except Exception as error:
            return self._failed("command", visitor, error)

    async def _new_event(self, visitor: Visitor) -> Reply:
        if self._drafts is None:  # pragma: no cover - wired in cli.build_front
            return Reply(TEXTS[visitor.lang].our_bug)
        old = await self._drafts.get(visitor.chat_id, visitor.user_id)
        if old is not None and old.step == "sent":  # its Create got no answer: say so first
            await self._drafts.drop(visitor.chat_id, visitor.user_id)
            return Reply(TEXTS[old.lang].ev_maybe_created, menu=True, music=self._music)
        draft = new_event.start(visitor.chat_id, visitor.user_id, visitor.lang)
        await self._drafts.save(draft)
        return self._ask(draft)

    async def _drop_draft(self, visitor: Visitor) -> None:
        if self._drafts is None:
            return
        try:
            with anyio.fail_after(BOOKKEEPING_SECONDS):
                await self._drafts.drop(visitor.chat_id, visitor.user_id)
        except Exception as error:  # an old draft only expires later
            log.warning("draft not dropped: error=%s at %s", type(error).__name__, where(error))

    async def _on_choice(self, visitor: Visitor, data: str) -> Reply:
        try:
            with anyio.fail_after(self._timeout):
                account = await self._accounts.account_for(visitor.user_id)
                if account is None:
                    return self._not_open(visitor)
                return await self._invite(visitor, account, data.split(":", 1)[1])
        except Exception as error:
            return self._failed("choice", visitor, error)

    def _ask(self, draft: Draft, problem: Problem | None = None) -> Reply:
        """The draft's current question with its keyboard and grey example; after a bad
        answer, what was wrong first."""
        asked = new_event.question(draft)
        text = asked.text
        if problem is not None:
            text = f"{new_event.problem_text(draft, problem)}\n\n{asked.text}"
        return Reply(text, keyboard=asked.keyboard, hint=asked.hint)

    async def _step(
        self, visitor: Visitor, account: Account, drafts: DbDrafts, draft: Draft, value: str
    ) -> Reply:
        """One answer to the open draft: the next question, the problem and the same one
        again, or (at the end) the event made with the person's own token. ✖️ Cancel works
        at every step and brings the menu back."""
        texts = TEXTS[draft.lang]
        if draft.step == "sent":  # a restart cut the last Create off: it MAY be made
            await drafts.drop(visitor.chat_id, visitor.user_id)
            return Reply(texts.ev_maybe_created, menu=True, music=self._music)
        if value in new_event.CANCEL_LABELS:
            await drafts.drop(visitor.chat_id, visitor.user_id)
            return Reply(texts.ev_cancelled, menu=True, music=self._music)
        if value in new_event.CREATE_LABELS and draft.step == "confirm":
            return await self._create_event(visitor, account, drafts, draft)
        answered = new_event.answer(draft, value, self._today())
        if isinstance(answered, str):
            return self._ask(draft, answered)
        await drafts.save(answered)
        return self._ask(answered)

    async def _create_event(
        self, visitor: Visitor, account: Account, drafts: DbDrafts, draft: Draft
    ) -> Reply:
        """✅ Create: the draft is marked SENT before create_event goes out (CLAUDE.md: a
        changing call is in flight before it's sent) - a second tap, or a restart, can't
        make the event twice. No answer = "it MAY be made, check first"; only a refusal
        (nothing saved) keeps the draft for another try."""
        texts = TEXTS[draft.lang]
        await drafts.save(replace(draft, step="sent"))
        created = await self._host_desk.create(account.token, new_event.create_arguments(draft))
        if created.kind == "refused":
            await drafts.save(draft)
            reason = texts.action_failed.format(reason=without_ids(created.reason))
            return Reply(reason, keyboard=new_event.question(draft).keyboard)
        await drafts.drop(visitor.chat_id, visitor.user_id)
        summary = new_event.summary(draft).replace("\n", "; ")
        if created.kind == "unknown":
            note = f"(/newevent: Create got no answer - the event MAY exist: {summary})"
            await self._note(visitor, account.display_name, note, texts.ev_maybe_created)
            return Reply(texts.ev_maybe_created, menu=True, music=self._music)
        text = texts.ev_created.format(title=created.title)
        await self._note(
            visitor, account.display_name, f"(made an event with /newevent: {summary})", text
        )
        return Reply(text, menu=True, music=self._music, host=True)

    async def _invite(self, visitor: Visitor, account: Account, event_id: str | None) -> Reply:
        """/invite: a new invite for the event they host (asks which, if several), with
        the 📤 Share button - made by eventer-mcp, no Claude."""
        texts = TEXTS[visitor.lang]
        invite = await self._host_desk.invite(account.token, event_id)
        match invite.kind:
            case "none":
                return Reply(texts.inv_none)
            case "pick":
                rows = tuple(
                    ((f"{e['title']} · {_short_date(e['date'])}", f"{INVITE_TAP}:{e['id']}"),)
                    for e in invite.events
                )
                return Reply(texts.inv_pick, choices=rows)
            case "refused":
                return Reply(texts.action_failed.format(reason=without_ids(invite.reason)))
            case _:
                pass
        code = invite.code
        link = f"https://t.me/{self._bot_username}?start={code}" if self._bot_username else code
        text = texts.inv_ready.format(title=invite.title, link=link)
        await self._note(visitor, account.display_name, "(/invite)", text)
        return Reply(text, link_button=self._share_button(link, [code], visitor.lang))

    async def _money(self, visitor: Visitor, account: Account) -> Reply:
        """💰: written by the bot from eventer-mcp's numbers (exact on any model)."""
        view = await self._host_desk.money(account.token, visitor.lang, self._today())
        if view is None:
            return Reply(TEXTS[visitor.lang].money_no_events)
        await self._note(visitor, account.display_name, "(tapped 💰 - the bot showed this)", view)
        return Reply(view)

    async def _tapped_lately(self, action_id: int, visitor: Visitor) -> bool:
        try:
            with anyio.fail_after(BOOKKEEPING_SECONDS):
                return await self._actions.decided_lately(action_id, user_id=visitor.user_id)
        except Exception:  # noqa: BLE001 - then it's the usual "expired"
            return False

    def _share_button(self, text: str, made: list[str], lang: Lang) -> tuple[str, str] | None:
        """📤 Share under an answer with ONE invite link of this bot whose code eventer-mcp
        made in this answer (`made`, from create_invite): Telegram's share page (pick a
        chat, the link is sent with a short line). The bot's own button is built from what
        the bot knows - a link only in Claude's words (an old one, a mistyped code, a link
        inside a guest's list item) gets none (review). Two codes: which one? None."""
        if self._invite_link is None or not made:
            return None
        known = {code.upper(): code for code in made}
        shown = {code.upper() for code in self._invite_link.findall(text)}
        codes = [known[code] for code in shown if code in known]
        if len(codes) != 1:
            return None
        link = f"https://t.me/{self._bot_username}?start={codes[0]}"
        texts = TEXTS[lang]
        query = urlencode({"url": link, "text": texts.share_invite_text}, quote_via=quote)
        return texts.share_invite, f"https://t.me/share/url?{query}"

    async def _remember_lang(self, visitor: Visitor) -> None:
        """For the bot's own messages to this person later (notices). Best effort, and only
        when it changed since this process last wrote it (not a write per message)."""
        if self._langs.get(visitor.user_id) == visitor.lang:
            return
        try:
            with anyio.fail_after(BOOKKEEPING_SECONDS):
                await self._accounts.set_lang(visitor.user_id, visitor.lang)
            self._langs[visitor.user_id] = visitor.lang
        except Exception as error:
            log.error("language not saved: error=%s at %s", type(error).__name__, where(error))

    async def _notices(
        self, visitor: Visitor, account: Account, done: list[tuple[TakenCall, ToolOutcome]]
    ) -> tuple[Notice, ...]:
        """Messages for the other people the successful calls involve (notices.py): ONE per
        person, one line per thing ("steaks" AND "cheese", two equal "beer ₪20" too), in
        their own language, and into their own history so Claude can explain it. Never the
        tapper; only people with an account here.

        NOTHING here may raise: the calls have run, and an error would turn "Done" into
        "something went wrong" - a double booking (CLAUDE.md). Each stage with I/O has its
        OWN limit and try, none nested in another: a slow stage costs only its own part
        (a slow Santa lookup can't cost the payment line; a slow history write can't stop
        the messages). Worst case before "Done": about 3 x BOOKKEEPING_SECONDS."""
        try:  # no I/O
            tells = [
                tell
                for call, outcome in done
                if not outcome.is_error
                for tell in who_to_tell(call.tool, outcome.text, tapper=account.display_name)
            ]
        except Exception as error:
            log.error("notices not worked out: error=%s at %s", type(error).__name__, where(error))
            return ()
        ok_calls = [call for call, outcome in done if not outcome.is_error]
        tells.extend(await self._santa_tells(account, ok_calls))  # its own limit and try
        return await self._deliver(visitor, tells)

    async def _deliver(self, visitor: Visitor, tells: list[Tell]) -> tuple[Notice, ...]:
        """Tells -> one Notice per person, in their language, also noted in their history.
        Never raises (see _notices); each stage with its own limit and try. `visitor` (who
        caused it) is never told."""
        if not tells:
            return ()
        try:
            with anyio.fail_after(BOOKKEEPING_SECONDS):
                contacts = await self._accounts.contacts(t.eventer_user_id for t in tells)
            notices, people = _group(tells, contacts, visitor.user_id)  # no I/O
        except Exception as error:
            log.error("notices not built: error=%s at %s", type(error).__name__, where(error))
            return ()
        # Insert-only into THEIR histories, without their chat locks (see CLAUDE.md), all in
        # one transaction: a draw for 20 guests is one round trip, not 20.
        try:
            with anyio.fail_after(BOOKKEEPING_SECONDS):
                await self._history.add_many(
                    [
                        NewTurn(
                            notice.telegram_user_id,
                            notice.telegram_user_id,
                            user_turn(
                                name=people[notice.telegram_user_id].display_name,
                                today=self._today(),
                                chat="private",
                                text="(no message from you: the bot told you this on its own)",
                            ),
                            notice.text,
                        )
                        for notice in notices
                    ]
                )
        except Exception as error:  # the messages still go; Claude just won't know
            log.error("notices not noted: error=%s at %s", type(error).__name__, where(error))
        return notices

    async def _santa_tells(self, account: Account, calls: list[TakenCall]) -> list[Tell]:
        """After a draw: the event's guests (the draw's result has only a count). Its own
        connection and limit: a slow or failing lookup costs only the Santa notices."""
        events = list(
            dict.fromkeys(
                event_id
                for call in calls
                if call.tool == "santa_draw"
                and isinstance(event_id := call.arguments.get("event_id"), str)
            )
        )
        if not events:
            return []
        tells: list[Tell] = []
        try:
            with anyio.fail_after(BOOKKEEPING_SECONDS):
                async with self._gateway.connect(account.token) as mcp:
                    for event_id in events:
                        guests = await mcp.call(GUESTS_LOOKUP, {"event_id": event_id})
                        if not guests.is_error:
                            tells.extend(santa_tells(guests.text))
        except Exception as error:
            log.error("santa guests not read: error=%s at %s", type(error).__name__, where(error))
        return tells

    async def _waiting(self, visitor: Visitor) -> tuple[str, ...]:
        """The live button's lines, for Claude's note. Best effort: without them Claude only
        doesn't know what's waiting."""
        try:
            with anyio.fail_after(BOOKKEEPING_SECONDS):
                return tuple(
                    await self._actions.waiting_lines(
                        chat_id=visitor.chat_id, user_id=visitor.user_id
                    )
                )
        except Exception as error:
            log.error("waiting not read: error=%s at %s", type(error).__name__, where(error))
            return ()

    async def _offer(self, visitor: Visitor, text: str, proposal: Proposal, name: str) -> Reply:
        """Claude's words + the bot's lines (already in `text`, see Conversation) and
        Confirm / Cancel. If the action can't be stored, the person is told to ask again -
        never a button that leads nowhere."""
        lines = [call_line(call, proposal.names, visitor.lang)[0] for call in proposal.calls]
        try:
            with anyio.fail_after(self._timeout):
                action_id, replaced = await self._actions.propose(
                    user_id=visitor.user_id,
                    chat_id=visitor.chat_id,
                    lang=visitor.lang,
                    proposal=proposal,
                    lines=lines,
                )
        except Exception as error:
            log.error("action not stored: error=%s at %s", type(error).__name__, where(error))
            lost = TEXTS[visitor.lang].action_lost
            # The history has Claude's "tap Confirm": tell it nothing will happen.
            await self._note(visitor, name, "(the Confirm button couldn't be shown)", lost)
            return Reply(f"{text}\n\n{lost}")
        if replaced:  # an earlier live button stops working: say so
            text = f"{text}\n{TEXTS[visitor.lang].action_replaced}"
        return Reply(text, confirm_action=action_id)

    async def _on_name_confirmed(self, visitor: Visitor, proposal: int) -> Reply:
        """The "Yes" tap under "The others will see you as ..." number `proposal`."""
        signing_up = replace(visitor, lang=visitor.app_lang)
        try:
            with anyio.fail_after(self._timeout):
                account = await self._accounts.account_for(visitor.user_id)
                if account is not None:  # tapped twice
                    return self._hello(visitor, account.display_name)
                signup = await self._accounts.signup_of(visitor.user_id)
                if (
                    signup is None
                    or signup.has_eventer_user
                    or signup.proposed_name is None
                    or signup.proposal != proposal  # under an older question
                ):
                    return self._text(signing_up, "old_button")
                return await self._create(signing_up, signup.proposed_name, signup)
        except Exception as error:
            return self._failed("name", visitor, error)

    async def _on_name_change(self, visitor: Visitor) -> Reply:
        """The "Change" tap: ask for the name again (any older "Yes" stops working)."""
        signing_up = replace(visitor, lang=visitor.app_lang)
        try:
            with anyio.fail_after(self._timeout):
                signup = await self._accounts.signup_of(visitor.user_id)
                if signup is None or signup.has_eventer_user:
                    return self._text(signing_up, "old_button")
                await self._accounts.propose_name(visitor.user_id, None)
        except Exception as error:
            return self._failed("name", visitor, error)
        return self._ask_name(signing_up, "ask_name_short")

    async def _reset(self, chat_id: int) -> None:
        await self._history.forget_chat(chat_id)

    async def on_spotify(self, visitor: Visitor, pasted: str | None = None) -> Reply:
        """/spotify: the host connects his Spotify once (S1). Only the owner: whoever
        connects decides whose account holds every party playlist. On the local bot the
        host sends back the address the browser showed (`pasted`; music/connect.py)."""
        texts = TEXTS[visitor.lang]
        connect = self._spotify_connect
        if not self._is_owner(visitor):
            return Reply(texts.spotify_only_host)
        if connect is None:
            return Reply(texts.spotify_not_set_up)
        again = (pasted or "").strip().lower() in AGAIN_WORDS  # "/spotify again"
        if connect.local and pasted and not again:
            done = await connect.finish_pasted(pasted)
            return Reply(texts.spotify_connected if done else texts.spotify_not_connected)
        account = await self._account_quietly(visitor)
        offer = await connect.offer(
            owner_token=account.token if account else None,
            chat_id=visitor.chat_id,
            lang=visitor.lang,
            again=again,
        )
        if offer.kind == "button" and offer.url is not None:
            text = texts.spotify_connect_local if connect.local else texts.spotify_connect
            return Reply(text, link_button=(texts.spotify_button, offer.url))
        return Reply(
            {
                "no_account": texts.spotify_no_account,
                "no_party": texts.spotify_no_party,
                "already": texts.spotify_already,
            }.get(offer.kind, texts.spotify_no_party)
        )

    async def _account_quietly(self, visitor: Visitor) -> Account | None:
        try:
            with anyio.fail_after(BOOKKEEPING_SECONDS):
                return await self._accounts.account_for(visitor.user_id)
        except Exception as error:
            log.warning("account not read: error=%s at %s", type(error).__name__, where(error))
            return None

    @property
    def spotify_connect(self) -> SpotifyConnect | None:
        return self._spotify_connect

    @property
    def owner_id(self) -> int | None:
        return self._owner_id

    @property
    def music(self) -> bool:
        return self._music

    def on_forget(self, visitor: Visitor) -> Reply:
        return Reply(TEXTS[visitor.lang].forget_ask, confirm_forget=int(self._now()))

    async def _on_action(self, visitor: Visitor, action_id: int, *, confirm: bool) -> Reply:
        """A tap on Confirm / Cancel. Confirm runs exactly the stored call, with the
        tapper's own token - no Claude. The reply is decided by what HAPPENED; writing it
        down afterwards (history, outcome) is best effort and can never turn a done action
        into "something went wrong" (the person would ask again: a double booking)."""
        texts = TEXTS[visitor.lang]
        try:  # nothing has run yet: any failure here is safe to retry
            with anyio.fail_after(self._timeout):
                account = await self._accounts.account_for(visitor.user_id)
                if account is None:
                    return self._not_open(visitor)
                decision: Literal["confirmed", "cancelled"] = (
                    "confirmed" if confirm else "cancelled"
                )
                action = await self._actions.take(
                    action_id, user_id=visitor.user_id, decision=decision
                )
        except Exception as error:
            return self._failed("action", visitor, error)
        if action is None:
            if await self._tapped_lately(action_id, visitor):
                return Reply("")  # a double tap: the first one already answered
            return Reply(texts.action_expired)
        texts = TEXTS[action.lang]  # the language its lines were written in, not the tap's
        tools = ",".join(action.tools)
        log.info("action %s: tools=%s telegram_user=%s", decision, tools, visitor.user_id)
        name = account.display_name
        if not confirm:
            note = f"(tapped Cancel: {tools} - nothing was done)"
            await self._note(visitor, name, note, texts.action_cancelled)
            return Reply(texts.action_cancelled)
        done: list[tuple[TakenCall, ToolOutcome]] = []
        try:
            with anyio.fail_after(self._timeout):
                async with self._gateway.connect(account.token) as mcp:
                    for call in action.calls:  # in order: as the person saw them
                        done.append((call, await mcp.call(call.tool, call.arguments)))
        except Exception as error:
            if len(done) < len(action.calls):  # else every result is known: a normal finish
                broken = action.calls[len(done)]  # sent (or about to be): may have happened
                log.error(
                    "confirmed action broke off: tool=%s error=%s at %s",
                    broken.tool,
                    type(error).__name__,
                    where(error),
                )
                rest = action.calls[len(done) + 1 :]
                text = "\n".join(
                    [
                        *_result_lines(done),
                        texts.action_maybe_line.format(line=broken.line),
                        *(texts.action_not_run_line.format(line=c.line) for c in rest),
                    ]
                )
                await self._finish(action.id, "unknown")
                note = _tap_note(done, f"{broken.tool} broke off - it MAY have happened")
                await self._note(visitor, name, note, text)
                # The calls before the break did happen: their people are told.
                return Reply(text, notices=await self._notices(visitor, account, done))
            log.error(
                "confirmed action closed badly (all calls answered): error=%s at %s",
                type(error).__name__,
                where(error),
            )
        refused = [outcome.is_error for _, outcome in done]
        if len(done) == 1:  # one action: the short form
            outcome = done[0][1]
            text = (
                texts.action_failed.format(reason=without_ids(outcome.text))
                if outcome.is_error
                else texts.action_done
            )
        else:
            text = "\n".join(_result_lines(done))
        result: Outcome = "refused" if all(refused) else "partial" if any(refused) else "done"
        await self._finish(action.id, result)
        await self._note(visitor, name, _tap_note(done), text)
        return Reply(text, notices=await self._notices(visitor, account, done))

    async def _note(self, visitor: Visitor, name: str, note: str, bot_text: str) -> None:
        """A tap's outcome in the history, as a turn: Claude reads it next time. Best
        effort: the action is already decided; a lost note is only logged. Not abandoned on
        the time limit (a late note could land after the next message's turn): the driver
        limits (db.connect_args) are what bound it."""
        try:
            with anyio.fail_after(BOOKKEEPING_SECONDS):
                turn = user_turn(name=name, today=self._today(), chat="private", text=note)
                await self._history.add(visitor.chat_id, visitor.user_id, turn, bot_text)
        except Exception as error:
            log.error("tap not noted: error=%s at %s", type(error).__name__, where(error))

    async def _finish(self, action_id: int, outcome: Outcome) -> None:
        try:
            with anyio.fail_after(BOOKKEEPING_SECONDS):
                await self._actions.finish(action_id, outcome)
        except Exception as error:
            log.error("outcome not saved: error=%s at %s", type(error).__name__, where(error))

    async def _record_cost(self, cost_row: int, progress: Progress) -> None:
        """Never fails the answer: a lost cost row only makes the totals a bit low (and
        looks like a cut answer to part 2's startup note). Its own short limit: the reply is
        sent after this, so a stuck database must not hold a finished answer back."""
        try:
            with anyio.fail_after(BOOKKEEPING_SECONDS):
                await self._usage.record(cost_row, progress.usage)
        except Exception as error:
            log.error("cost not recorded: error=%s at %s", type(error).__name__, where(error))

    async def _on_forget_confirmed(self, visitor: Visitor) -> Reply:
        # First, whatever happens next: once the language row may be gone, it must be
        # written again (clearing too early costs one extra write at most).
        self._langs.pop(visitor.user_id, None)
        try:
            with anyio.fail_after(self._timeout):
                await self._accounts.forget(visitor.user_id)
                await self._history.forget_person(visitor.user_id)
                await self._usage.forget(visitor.user_id)
                await self._actions.forget(visitor.user_id)
                if self._drafts is not None:
                    await self._drafts.forget(visitor.user_id)
        except Exception as error:
            return self._failed("forget", visitor, error)
        log.info("forgotten: telegram_user=%s", visitor.user_id)
        return Reply(TEXTS[visitor.lang].forgotten, remove_keyboard=True)

    # --- sign-up steps ----------------------------------------------------------------------

    async def _start(
        self, visitor: Visitor, signup: PendingSignup | None, payload: str | None
    ) -> Reply:
        """Step 1 for someone without an account: /start, /start <code>, or a code typed."""
        if signup is not None and signup.has_eventer_user:  # named, not joined yet
            if payload is not None:
                await self._accounts.start_signup(visitor.user_id, payload)
                return await self._join_first(visitor, replace(signup, invite_code=payload))
            return await self._without_invite(visitor)
        if payload is None and not self._is_owner(visitor):
            return self._not_open(visitor)
        if payload is not None and not INVITE_CODE.fullmatch(payload):
            return self._refused(visitor, "bad")  # nothing created for junk
        await self._accounts.start_signup(visitor.user_id, payload)
        return self._ask_name(visitor, "ask_name")

    async def _take_name(self, visitor: Visitor, text: str, signup: PendingSignup) -> Reply:
        suggestion = _usable_name(visitor.telegram_name)
        name = _usable_name(text)
        if name is None:
            texts = TEXTS[visitor.lang]
            return Reply(texts.name_again.format(max=DISPLAY_NAME_MAX), suggest_name=suggestion)
        if name == suggestion:  # the button (or their own Telegram name typed): no question
            return await self._create(visitor, name, signup)
        proposal = await self._accounts.propose_name(visitor.user_id, name)
        return Reply(TEXTS[visitor.lang].confirm_name.format(name=name), confirm_name=proposal)

    async def _create(self, visitor: Visitor, name: str, signup: PendingSignup) -> Reply:
        """Step 3: the eventer user, kept with the sign-up; then step 4 (or the owner's end)."""
        if signup.invite_code is None and not self._is_owner(visitor):
            return self._not_open(visitor)  # only the owner signs up without an invite
        try:
            created = await self._admin.create_user(name)
        except AdminError as error:
            if error.status == 400:  # the server didn't accept the name
                texts = TEXTS[visitor.lang]
                return Reply(texts.name_again.format(max=DISPLAY_NAME_MAX))
            raise
        await self._accounts.set_eventer_user(
            visitor.user_id, display_name=name, eventer_user_id=created.user_id, token=created.token
        )
        log.info(
            "eventer user created: telegram_user=%s eventer_user=%s",
            visitor.user_id,
            created.user_id,
        )
        named = replace(
            signup, display_name=name, eventer_user_id=created.user_id, token=created.token
        )
        if signup.invite_code is None:
            return await self._without_invite(visitor)
        return await self._join_first(visitor, named)

    async def _join_first(self, visitor: Visitor, signup: PendingSignup) -> Reply:
        """Step 4: join with the sign-up's eventer user; only then is there an account."""
        if signup.token is None or signup.invite_code is None:  # pragma: no cover - callers check
            return self._not_open(visitor)
        outcome, title, event_id = await self._attempt_join(signup.token, signup.invite_code)
        if outcome == "trouble":  # the code may be fine: keep it, the next message retries
            log.warning("join failed on the server: telegram_user=%s", visitor.user_id)
            return self._text(visitor, "planner_trouble")
        if outcome not in ("joined", "already"):
            await self._accounts.drop_invite(visitor.user_id)  # wait for a new link
            log.info("join refused: telegram_user=%s reason=%s", visitor.user_id, outcome)
            return self._refused(visitor, outcome)
        account = await self._accounts.finish_signup(visitor.user_id)
        log.info("signed up and joined: telegram_user=%s", visitor.user_id)
        # "already": they were in before (a retry after a lost answer) - the host isn't told
        new = (signup.token, event_id) if outcome == "joined" else None
        return await self._welcome(visitor, account.display_name, title, tell_host=new)

    async def _without_invite(self, visitor: Visitor) -> Reply:
        """Named, no (working) invite: the owner is done; anyone else needs a link."""
        if not self._is_owner(visitor):
            return self._not_open(visitor)
        account = await self._accounts.finish_signup(visitor.user_id)
        log.info("owner signed up: telegram_user=%s", visitor.user_id)
        return Reply(
            TEXTS[visitor.lang].welcome_owner.format(name=account.display_name),
            menu=True,
            music=self._music,
        )

    # --- joining ----------------------------------------------------------------------------

    async def _join_more(self, visitor: Visitor, token: str, name: str, code: str) -> Reply:
        """Someone with an account opened another invite link."""
        outcome, title, event_id = await self._attempt_join(token, code)
        if outcome == "already":
            return replace(
                self._text(visitor, "already_joined", title=title), menu=True, music=self._music
            )
        if outcome == "trouble":
            log.warning("join failed on the server: telegram_user=%s", visitor.user_id)
            return self._text(visitor, "planner_trouble")
        if outcome != "joined":
            log.info("join refused: telegram_user=%s reason=%s", visitor.user_id, outcome)
            return self._refused(visitor, outcome)
        log.info("joined: telegram_user=%s", visitor.user_id)
        return await self._welcome(
            visitor, name, title, tell_host=(token, event_id), first_party=False
        )

    async def _attempt_join(self, token: str, code: str) -> tuple[JoinOutcome, str, str]:
        """(what happened, the event's title, its id). Network errors are raised: nothing
        is lost, the caller can try again."""
        if not INVITE_CODE.fullmatch(code):
            return "bad", "", ""
        async with self._gateway.connect(token) as mcp:
            outcome = await mcp.call("join_event", {"invite_code": code})
        if outcome.is_error:
            return _refusal(outcome.text), "", ""
        result = json.loads(outcome.text)
        event = result["event"]
        joined: JoinOutcome = "already" if result["already_member"] else "joined"
        return joined, event["title"], str(event.get("id") or "")

    async def _welcome(
        self,
        visitor: Visitor,
        name: str,
        title: str,
        *,
        tell_host: tuple[str, str] | None,
        first_party: bool = True,
    ) -> Reply:
        """The welcome (the first party explains the bot) and, for a NEW member, a message
        to the host. `tell_host`: (the newcomer's token, the event's id). The join has
        HAPPENED: nothing here may turn it into "something went wrong" (no welcome, no menu,
        and the next message would go to Claude) - every step after it is best effort."""
        texts = TEXTS[visitor.lang]
        template = texts.joined if first_party else texts.joined_more
        welcome = template.format(name=name, title=title)
        await self._remember_lang(visitor)  # best effort itself
        # Saved as a normal turn, so Claude's next answer knows what just happened.
        turn = user_turn(name=name, today=self._today(), chat="private", text=JOIN_TURN_TEXT)
        try:  # add_many: an insert abandoned at its limit (its late finish is harmless)
            with anyio.fail_after(BOOKKEEPING_SECONDS):
                await self._history.add_many(
                    [NewTurn(visitor.chat_id, visitor.user_id, turn, welcome)]
                )
        except Exception as error:  # Claude just won't know they were welcomed
            log.error("welcome not noted: error=%s at %s", type(error).__name__, where(error))
        notices = await self._tell_host(visitor, *tell_host, name, title) if tell_host else ()
        return Reply(welcome, menu=True, music=self._music, notices=notices)

    async def _tell_host(
        self, visitor: Visitor, token: str, event_id: str, name: str, title: str
    ) -> tuple[Notice, ...]:
        """ "Dana joined ..." to the event's host only. The join has happened: nothing here
        may raise (the newcomer would see an error and the host would hear nothing). The
        guest list is read as the newcomer (any member may), with its own limit."""
        if not event_id:
            return ()
        try:
            with anyio.fail_after(BOOKKEEPING_SECONDS):
                async with self._gateway.connect(token) as mcp:
                    guests = await mcp.call(GUESTS_LOOKUP, {"event_id": event_id})
            tells = [] if guests.is_error else host_tells(guests.text, who=name, title=title)
        except Exception as error:
            log.error("host not found: error=%s at %s", type(error).__name__, where(error))
            return ()
        return await self._deliver(visitor, tells)

    # --- small helpers ----------------------------------------------------------------------

    def _is_owner(self, visitor: Visitor) -> bool:
        return self._owner_id is not None and visitor.user_id == self._owner_id

    def _ask_name(self, visitor: Visitor, key: Literal["ask_name", "ask_name_short"]) -> Reply:
        text = getattr(TEXTS[visitor.lang], key)
        return Reply(text, suggest_name=_usable_name(visitor.telegram_name))

    def _hello(self, visitor: Visitor, name: str) -> Reply:
        return Reply(TEXTS[visitor.lang].hello.format(name=name), menu=True, music=self._music)

    def _not_open(self, visitor: Visitor) -> Reply:
        return Reply(TEXTS[visitor.lang].not_open.format(user_id=visitor.user_id))

    def _refused(self, visitor: Visitor, outcome: JoinOutcome) -> Reply:
        texts = TEXTS[visitor.lang]
        text = {"removed": texts.invite_removed, "too_many": texts.invite_too_many}.get(
            outcome, texts.bad_invite
        )
        return Reply(text, remove_keyboard=True)

    @staticmethod
    def _text(visitor: Visitor, key: str, **values: str) -> Reply:
        return Reply(getattr(TEXTS[visitor.lang], key).format(**values))

    def _failed(self, step: str, visitor: Visitor, error: Exception) -> Reply:
        log.error(
            "%s failed: error=%s at %s telegram_user=%s",
            step,
            type(error).__name__,
            where(error),
            visitor.user_id,
        )
        # Nothing half-done is lost: a sign-up keeps its step, and joining twice is
        # harmless ("already"), so "try again" is always safe here.
        return Reply(failure_message(error, TEXTS[visitor.lang]))


# eventer-mcp's refusal texts for join_event (services/invites.py). MCP tool errors carry
# no error codes, so they're matched by text - each one pinned by a test against the real
# server, and "P1 asks" has structured error kinds. Anything NOT listed is server trouble.
REFUSALS: tuple[tuple[str, JoinOutcome], ...] = (
    ("Too many wrong invite codes", "too_many"),
    ("The host removed you from this event", "removed"),
    ("isn't valid. Check the code with the host", "bad"),  # unknown code
    ("This invite code has expired", "bad"),
    ("This invite code has been used up", "bad"),
)


def _refusal(server_text: str) -> JoinOutcome:
    """Why eventer-mcp refused a join. An unknown text (a lost database connection, a race's
    "try again", the SDK's generic error) is trouble, NOT a bad code: throwing a good invite
    away would send the guest to the host for nothing."""
    for marker, outcome in REFUSALS:
        if marker in server_text:
            return outcome
    return "trouble"


def _needs_an_invite(signup: PendingSignup | None) -> bool:
    """Not signing up yet, or named and waiting for a working invite (the last was refused)."""
    return signup is None or (signup.has_eventer_user and signup.invite_code is None)


def invite_code_in(text: str) -> str | None:
    """The invite code in a message ("Y2SX25KC", "Код приглашения: Y2SX25KC"), if any."""
    match = SPACED_CODE.fullmatch(text.strip()) or TYPED_CODE.search(text)
    return match.group(1) + match.group(2) if match else None


def _usable_name(text: str) -> str | None:
    """A display name from what the person typed (or their Telegram name), or None if it
    can't be one: a command, a menu button, empty, too long, or a sentence (asked again
    rather than cut)."""
    if text.strip().startswith("/") or text.strip() in MENU_LABELS:
        return None  # a command, or a menu button tapped instead of typing a name
    name = clean_name(text)
    words = text.split()
    if name == UNNAMED or len(" ".join(words)) > DISPLAY_NAME_MAX:
        return None
    if len(words) > DISPLAY_NAME_MAX_WORDS:
        return None
    return name


def _result_lines(done: list[tuple[TakenCall, ToolOutcome]]) -> list[str]:
    """One line per call that ran: ✅ the line the person saw, or ❌ it + the server's reason.
    Calls of the same kind in a row share one heading (George: "Add an expense" once)."""
    return grouped(
        [
            ("❌", f"{call.line}: {without_ids(outcome.text)}")
            if outcome.is_error
            else ("✅", call.line)
            for call, outcome in done
        ]
    )


def _tap_note(done: list[tuple[TakenCall, ToolOutcome]], broke: str | None = None) -> str:
    """For Claude's next answer: what each confirmed call returned."""
    results = "; ".join(f"{call.tool} -> {outcome.text}" for call, outcome in done)
    tail = f"; {broke}" if broke else ""
    return f"(tapped Confirm. Results: {results or '-'}{tail})"


ID = re.compile(r"\b(?:evt|usr|itm|exp|pay|inv)_[a-z0-9]+\b")


def without_ids(text: str) -> str:
    """A server message for a person: its ids (evt_..., usr_...) mean nothing to them."""
    return ID.sub("…", text)


def _group(
    tells: list[Tell], contacts: dict[str, Contact], tapper: int
) -> tuple[tuple[Notice, ...], dict[int, Contact]]:
    """Tells -> one Notice per person (a line per tell, in their language). Two equal
    expenses ARE two expenses; only a draw is the same news twice."""
    lines: dict[int, list[str]] = {}
    people: dict[int, Contact] = {}
    for tell in tells:
        contact = contacts.get(tell.eventer_user_id)
        if contact is None or contact.telegram_user_id == tapper:
            continue
        text = getattr(TEXTS[contact.lang], tell.key).format(**tell.values)
        mine = lines.setdefault(contact.telegram_user_id, [])
        if tell.key != "notice_santa" or text not in mine:
            mine.append(text)
        people[contact.telegram_user_id] = contact
    return tuple(Notice(user_id, "\n".join(lines[user_id])) for user_id in people), people


def _short_date(iso: str) -> str:
    """ "2026-12-31" -> "31.12"."""
    return f"{iso[8:10]}.{iso[5:7]}" if len(iso) >= 10 else iso
