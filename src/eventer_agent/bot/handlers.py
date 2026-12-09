"""What the bot does with each Telegram update. Thin on purpose: read the update, call
one function, send the reply. The logic lives in agent/conversation.py.
"""

from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import ContextTypes

from eventer_agent.agent.conversation import Conversation, Incoming

CONVERSATION = "conversation"  # key in application.bot_data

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
    await message.reply_text("Done - I've forgotten our recent conversation.")


async def chat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """A text message in a private chat: answer it with the agent."""
    message = update.effective_message
    user = update.effective_user
    if message is None or user is None or not message.text:
        return
    await context.bot.send_chat_action(chat_id=message.chat_id, action=ChatAction.TYPING)
    incoming = Incoming(
        chat_id=message.chat_id, user_id=user.id, name=user.first_name, text=message.text
    )
    for part in await _conversation(context).reply_to(incoming):
        await message.reply_text(part)
