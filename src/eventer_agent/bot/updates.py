"""How Telegram updates are run: in parallel across chats, in order within a chat.

python-telegram-bot hands every update to an update processor. Its own limit is a
semaphore taken FIRST, around everything - so an update waiting for its chat would still
hold a global slot, and one person sending 30 quick messages could stall everyone. This
processor does it the other way round:

    1. the chat's place in line (a lock per chat, first come first served) - before any
       handler code runs, so "typing…" or a button answer can't let a later message of
       the same chat overtake an earlier one;
    2. then one of the bot's own `MAX_ANSWERS` slots - a waiting message holds none;
    3. at most one message running and one waiting per chat: anything more gets an instant
       "one moment" reply and isn't answered (it also caps what one person can spend).

Only updates a handler acts on (`counts`, derived from the registered handlers) take a
place in line; the rest (an edited message, which is ignored on purpose) pass through.

NOTHING before an update takes its place in line may await: an await lets the next update
of the same chat run first and overtake it (a "Change" tap overtaken by the typed name).
So a tap's button press - which must be acknowledged early, Telegram refuses an answer to a
press more than a few seconds old - is acknowledged by a background task, started while
the tap already holds its place.

The locks live in memory: correct for ONE bot process (Render's free plan runs one
instance). Running more than one needs the order kept somewhere shared first.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any
from weakref import WeakValueDictionary

import anyio
from telegram import Update
from telegram.error import TelegramError
from telegram.ext import BaseUpdateProcessor

from eventer_agent.agent.errors import where
from eventer_agent.agent.texts import TEXTS, lang_of

log = logging.getLogger(__name__)

MAX_ANSWERS = 16  # at once, across chats; a party is tens of people (and Claude's rate limit)
MAX_PER_CHAT = 2  # one running + one waiting
# python-telegram-bot's own limit, taken before ours: only a bound on updates held in
# memory (waiting ones included), not on answers.
MAX_UPDATES_IN_FLIGHT = 256


class ChatOrderedProcessor(BaseUpdateProcessor):
    def __init__(
        self,
        counts: Callable[[object], bool],
        *,
        max_answers: int = MAX_ANSWERS,
        max_per_chat: int = MAX_PER_CHAT,
    ) -> None:
        super().__init__(max_concurrent_updates=MAX_UPDATES_IN_FLIGHT)
        self._counts = counts
        self._answers = anyio.Semaphore(max_answers)
        self._max_per_chat = max_per_chat
        # A lock lives while someone holds or waits for it; idle chats cost nothing.
        self._chat_locks: WeakValueDictionary[int, anyio.Lock] = WeakValueDictionary()
        self._in_chat: dict[int, int] = {}  # updates running or waiting, per chat
        self._acks: set[asyncio.Task[None]] = set()  # kept so they aren't garbage-collected

    async def do_process_update(self, update: object, coroutine: Awaitable[Any]) -> None:
        chat_id = _chat_of(update)
        if chat_id is None or not self._counts(update):  # nothing a handler acts on
            await coroutine
            return
        if self._in_chat.get(chat_id, 0) >= self._max_per_chat:
            _drop(coroutine)
            await _say_busy(update)
            log.info("busy: chat=%s update dropped", chat_id)
            return
        # From here to taking the chat's lock: no await (see the module docstring).
        self._in_chat[chat_id] = self._in_chat.get(chat_id, 0) + 1
        self._acknowledge_tap_soon(update)
        try:
            async with self._lock(chat_id), self._answers:
                await coroutine
        finally:
            self._in_chat[chat_id] -= 1
            if not self._in_chat[chat_id]:
                del self._in_chat[chat_id]

    def _acknowledge_tap_soon(self, update: object) -> None:
        """Stop a tapped button's spinner without waiting for it here."""
        if isinstance(update, Update) and update.callback_query is not None:
            task = asyncio.get_running_loop().create_task(_acknowledge_tap(update))
            self._acks.add(task)
            task.add_done_callback(self._acknowledged)

    def _acknowledged(self, task: asyncio.Task[None]) -> None:
        self._acks.discard(task)
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:  # by type and place only, like every other error (CLAUDE.md)
            log.error(
                "tap acknowledgement failed: error=%s at %s", type(error).__name__, where(error)
            )

    def _lock(self, chat_id: int) -> anyio.Lock:
        lock = self._chat_locks.get(chat_id)
        if lock is None:
            lock = anyio.Lock()
            self._chat_locks[chat_id] = lock
        return lock

    async def initialize(self) -> None:
        """Nothing to set up."""

    async def shutdown(self) -> None:
        """Let the last tap acknowledgements finish (they're short and never raise)."""
        await asyncio.gather(*self._acks, return_exceptions=True)


def _chat_of(update: object) -> int | None:
    if isinstance(update, Update) and update.effective_chat is not None:
        return update.effective_chat.id
    return None


def _drop(coroutine: Awaitable[Any]) -> None:
    """The handler coroutine won't run: close it, or Python warns it was never awaited."""
    close = getattr(coroutine, "close", None)
    if close is not None:
        close()


async def _acknowledge_tap(update: Update) -> None:
    """The early answer to a button press (the handler's own answer is then refused by
    Telegram, which it ignores)."""
    if update.callback_query is not None:
        with suppress(TelegramError):
            await update.callback_query.answer()


async def _say_busy(update: object) -> None:
    """The instant "one moment" - outside the chat's line, so it never waits."""
    if not isinstance(update, Update):
        return
    user, message = update.effective_user, update.effective_message
    texts = TEXTS[lang_of(user.language_code if user else None, message.text if message else None)]
    with suppress(TelegramError):  # a failed "busy" must not break anything else
        if update.callback_query is not None:
            await update.callback_query.answer(texts.busy)
        elif message is not None:
            await message.reply_text(texts.busy)
