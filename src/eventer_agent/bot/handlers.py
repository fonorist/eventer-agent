"""What the bot does with each Telegram update. Thin on purpose: read the update, call
one function, send the reply. The logic lives in agent/conversation.py.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from telegram import Bot, Update
from telegram.constants import ChatAction
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from eventer_agent.agent.conversation import Conversation, Incoming
from eventer_agent.agent.texts import TEXTS, lang_of
from eventer_agent.bot.render import split_for_telegram

log = logging.getLogger(__name__)

CONVERSATION = "conversation"  # key in application.bot_data
TYPING_EVERY_SECONDS = 4.0  # Telegram shows "typing…" for about 5 seconds

HELP_TEXT = (
    "I'm EventerBot. I help plan our party: who brings what, the shopping list, shared "
    "expenses and a secret Santa. Just write to me in plain words.\n\n"
    "Commands:\n"
    "/start - say hello\n"
    "/help - this message\n"
    "/reset - forget our recent conversation"
)


def _conversation(context: ContextTypes.DEFAULT_TYPE) -> Conversation:
    return context.bot_data[CONVERSATION]


@asynccontextmanager
async def keep_typing(
    bot: Bot, chat_id: int, every: float = TYPING_EVERY_SECONDS
) -> AsyncIterator[None]:
    """Show "typing…" for as long as the block runs (an answer can take a minute)."""

    async def show() -> None:
        # A failed "typing…" must never break the answer itself.
        with suppress(TelegramError):
            await bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)

    async def repeat() -> None:
        while True:
            await asyncio.sleep(every)
            await show()

    await show()  # at once, not only after the first interval
    task = asyncio.create_task(repeat())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None:
        return
    user = update.effective_user
    name = user.first_name if user else "there"
    await message.reply_text(f"Hi {name}! {HELP_TEXT}")


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None:
        return
    await message.reply_text(HELP_TEXT)


async def reset(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None:
        return
    _conversation(context).reset(message.chat_id)
    user = update.effective_user
    lang = lang_of(user.language_code if user else None)
    await message.reply_text(TEXTS[lang].reset_done)


async def chat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """A text message in a private chat: answer it with the agent."""
    message = update.effective_message
    user = update.effective_user
    if message is None or user is None or not message.text:
        return
    incoming = Incoming(
        chat_id=message.chat_id,
        user_id=user.id,
        name=user.first_name,
        text=message.text,
        lang=lang_of(user.language_code, message.text),
    )
    async with keep_typing(context.bot, message.chat_id):
        reply = await _conversation(context).reply_to(incoming)
    for part in split_for_telegram(reply):
        await message.reply_text(part)


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Anything a handler didn't catch (e.g. Telegram refused to send). Logged by type
    only: the error's text could contain message content."""
    error = context.error
    update_id = update.update_id if isinstance(update, Update) else None
    log.error("handler failed: error=%s update_id=%s", type(error).__name__, update_id)
