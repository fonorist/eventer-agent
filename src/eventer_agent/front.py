"""The front desk: what each message from a person means, before Claude sees anything.

    /start <code>   (invite link t.me/<bot>?start=<code>)
      no account -> ask once for the name the others will see -> sign up -> join
      has account -> join that event
    /start          the owner may sign up without an invite (to create an event); others
                    are told to open their invite link
    any text        signing up? -> it's their name.  has account? -> the conversation
                    (Claude).  neither -> "open your invite link" (the owner: sign up)
    a name          the name is set once, so a TYPED name is confirmed first ("Yes" /
                    "Change" buttons): "hi" must not become someone's name by accident.
                    Tapping the Telegram-name button needs no confirmation.
    /forget         asks, then deletes their account here + their messages

Signing up = an eventer user created through the admin endpoint, its token stored
encrypted (accounts.py). Joining = `join_event` called directly with their token -
deterministic, no Claude call - then a fixed welcome that asks about food. The welcome is
saved in the history, so Claude understands an answer like "I'm vegetarian".

Like the conversation: every failure becomes a short message in the person's language;
logs get ids and error types only, never names, codes, tokens or message text.
"""

import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date

import anyio

from eventer_agent.accounts import DbAccounts
from eventer_agent.agent.conversation import (
    ANSWER_TIMEOUT_SECONDS,
    Account,
    Conversation,
    Incoming,
    failure_message,
    where,
)
from eventer_agent.agent.history import History
from eventer_agent.agent.prompts import UNNAMED, clean_name, today_in_israel, user_turn
from eventer_agent.agent.texts import TEXTS, Lang, Texts
from eventer_agent.gateway.admin import AdminClient, AdminError
from eventer_agent.gateway.mcp_client import McpGateway

log = logging.getLogger(__name__)

DISPLAY_NAME_MAX = 40  # eventer-mcp allows 60; 40 reads well in guest lists and chats
DISPLAY_NAME_MAX_WORDS = 4  # more is a sentence ("Create a party on..."), not a name
# eventer-mcp invite codes are 8 letters/digits; Telegram's /start payload allows
# A-Z a-z 0-9 _ - up to 64. Anything else isn't a code of ours.
INVITE_CODE = re.compile(r"[A-Za-z0-9]{4,32}")


@dataclass(frozen=True)
class Reply:
    """What to send back. Buttons are drawn by bot/handlers.py."""

    text: str
    suggest_name: str | None = None  # a one-tap keyboard button that sends this name
    remove_keyboard: bool = False  # the name keyboard is no longer needed
    confirm_forget: bool = False  # an inline "Yes, delete" button
    confirm_name: bool = False  # inline "Yes" / "Change" buttons


@dataclass(frozen=True)
class Visitor:
    """Who wrote, from the Telegram update (never from the message text)."""

    chat_id: int
    user_id: int
    telegram_name: str
    lang: Lang  # texts.lang_of: the message's letters first, then the Telegram app language
    # The Telegram app language alone. Used while signing up: the message then is a NAME,
    # and "Liza" in Latin letters says nothing about the language Liza reads.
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
        owner_id: int | None,
        timeout: float = ANSWER_TIMEOUT_SECONDS,
        today: Callable[[], date] = today_in_israel,
    ) -> None:
        self._accounts = accounts
        self._history = history
        self._conversation = conversation
        self._admin = admin
        self._gateway = gateway
        self._owner_id = owner_id
        self._timeout = timeout
        self._today = today

    # --- entry points (bot/handlers.py) ---------------------------------------------------

    async def on_start(self, visitor: Visitor, payload: str | None) -> Reply:
        texts = TEXTS[visitor.lang]
        try:
            with anyio.fail_after(self._timeout):
                account = await self._accounts.account_for(visitor.user_id)
                if account is not None:
                    if payload is None:
                        return Reply(texts.hello.format(name=account.display_name))
                    return await self._join(visitor, account, payload)
                if payload is None and visitor.user_id != self._owner_id:
                    return Reply(texts.not_open.format(user_id=visitor.user_id))
                return await self._ask_name(visitor, payload)
        except Exception as error:
            return self._failed("start", visitor, error)

    async def on_text(self, visitor: Visitor, text: str) -> Reply:
        texts = TEXTS[visitor.lang]
        try:
            with anyio.fail_after(self._timeout):
                if await self._accounts.account_for(visitor.user_id) is None:
                    signup = await self._accounts.signup_of(visitor.user_id)
                    if signup is not None:
                        return await self._take_name(replace(visitor, lang=visitor.app_lang), text)
                    if visitor.user_id == self._owner_id:
                        return await self._ask_name(visitor, None)
                    return Reply(texts.not_open.format(user_id=visitor.user_id))
        except Exception as error:
            return self._failed("text", visitor, error)
        # Has an account: the conversation (it has its own time limit and error handling).
        incoming = Incoming(
            chat_id=visitor.chat_id,
            user_id=visitor.user_id,
            name=visitor.telegram_name,
            text=text,
            lang=visitor.lang,
        )
        return Reply(await self._conversation.reply_to(incoming))

    async def on_name_confirmed(self, visitor: Visitor) -> Reply:
        """The "Yes" tap under "The others will see you as ..."."""
        try:
            with anyio.fail_after(self._timeout):
                account = await self._accounts.account_for(visitor.user_id)
                if account is not None:  # tapped twice, or an old button
                    return Reply(TEXTS[visitor.lang].hello.format(name=account.display_name))
                signup = await self._accounts.signup_of(visitor.user_id)
                if signup is None or signup.proposed_name is None:  # old button
                    return Reply(TEXTS[visitor.lang].not_open.format(user_id=visitor.user_id))
                return await self._create(visitor, signup.proposed_name, signup.invite_code)
        except Exception as error:
            return self._failed("name", visitor, error)

    async def on_name_change(self, visitor: Visitor) -> Reply:
        """The "Change" tap: ask for the name again."""
        try:
            with anyio.fail_after(self._timeout):
                await self._accounts.propose_name(visitor.user_id, None)
        except Exception as error:
            return self._failed("name", visitor, error)
        return Reply(
            TEXTS[visitor.lang].ask_name_short, suggest_name=_usable_name(visitor.telegram_name)
        )

    async def reset(self, chat_id: int) -> None:
        """/reset: Claude starts this chat over (the account stays)."""
        await self._history.forget_chat(chat_id)

    def on_forget(self, visitor: Visitor) -> Reply:
        return Reply(TEXTS[visitor.lang].forget_ask, confirm_forget=True)

    async def on_forget_confirmed(self, visitor: Visitor) -> Reply:
        try:
            with anyio.fail_after(self._timeout):
                await self._accounts.forget(visitor.user_id)
                await self._history.forget_person(visitor.user_id)
        except Exception as error:
            return self._failed("forget", visitor, error)
        log.info("forgotten: telegram_user=%s", visitor.user_id)
        return Reply(TEXTS[visitor.lang].forgotten, remove_keyboard=True)

    # --- steps --------------------------------------------------------------------------

    async def _ask_name(self, visitor: Visitor, payload: str | None) -> Reply:
        await self._accounts.start_signup(visitor.user_id, payload)
        suggestion = _usable_name(visitor.telegram_name)
        return Reply(TEXTS[visitor.lang].ask_name, suggest_name=suggestion)

    async def _take_name(self, visitor: Visitor, text: str) -> Reply:
        texts = TEXTS[visitor.lang]
        suggestion = _usable_name(visitor.telegram_name)
        name = _usable_name(text)
        if name is None:
            return Reply(texts.name_again.format(max=DISPLAY_NAME_MAX), suggest_name=suggestion)
        if name == suggestion:  # the button (or their own Telegram name typed): no question
            signup = await self._accounts.signup_of(visitor.user_id)
            return await self._create(visitor, name, signup.invite_code if signup else None)
        await self._accounts.propose_name(visitor.user_id, name)
        return Reply(texts.confirm_name.format(name=name), confirm_name=True)

    async def _create(self, visitor: Visitor, name: str, invite_code: str | None) -> Reply:
        """Sign up for good: an eventer user, the encrypted token, then join (if invited)."""
        texts = TEXTS[visitor.lang]
        try:
            created = await self._admin.create_user(name)
        except AdminError as error:
            if error.status == 400:  # the server didn't accept the name
                return Reply(texts.name_again.format(max=DISPLAY_NAME_MAX))
            raise
        # If saving fails now, the new eventer user stays unused (harmless): the sign-up is
        # still open, so sending the name again creates a fresh one.
        account = await self._accounts.add(
            visitor.user_id,
            eventer_user_id=created.user_id,
            display_name=name,
            token=created.token,
        )
        log.info(
            "signed up: telegram_user=%s eventer_user=%s invited=%s",
            visitor.user_id,
            created.user_id,
            invite_code is not None,
        )
        if invite_code is None:  # the owner, here to create an event
            return Reply(texts.welcome_owner.format(name=name), remove_keyboard=True)
        return await self._join(visitor, account, invite_code)

    async def _join(self, visitor: Visitor, account: Account, code: str) -> Reply:
        texts = TEXTS[visitor.lang]
        if not INVITE_CODE.fullmatch(code):
            return Reply(texts.bad_invite, remove_keyboard=True)
        async with self._gateway.connect(account.token) as mcp:
            outcome = await mcp.call("join_event", {"invite_code": code})
        if outcome.is_error:  # unknown, expired, or too many wrong codes
            log.info("join refused: telegram_user=%s", visitor.user_id)
            return Reply(texts.bad_invite, remove_keyboard=True)
        title = json.loads(outcome.text)["event"]["title"]
        name = account.display_name or visitor.telegram_name
        welcome = texts.joined.format(name=name, title=title)
        # Saved as a normal turn, so Claude's next answer knows what just happened.
        turn = user_turn(name=name, today=self._today(), chat="private", text=f"/start {code}")
        await self._history.add(visitor.chat_id, visitor.user_id, turn, welcome)
        log.info("joined: telegram_user=%s", visitor.user_id)
        return Reply(welcome, remove_keyboard=True)

    def _failed(self, step: str, visitor: Visitor, error: Exception) -> Reply:
        log.error(
            "%s failed: error=%s at %s telegram_user=%s",
            step,
            type(error).__name__,
            where(error),
            visitor.user_id,
        )
        texts: Texts = TEXTS[visitor.lang]
        # A failed join can simply be retried: joining twice is harmless ("already in").
        return Reply(failure_message(error, texts))


def _usable_name(text: str) -> str | None:
    """A display name from what the person typed (or their Telegram name), or None if it
    can't be one: a command, empty, too long, or a sentence (asked again rather than cut)."""
    if text.strip().startswith("/"):
        return None
    name = clean_name(text)
    words = text.split()
    if name == UNNAMED or len(" ".join(words)) > DISPLAY_NAME_MAX:
        return None
    if len(words) > DISPLAY_NAME_MAX_WORDS:
        return None
    return name
