"""What the bot does with each Telegram update.

B0: /start, /help and an echo in private chats - enough to prove the bot is wired up.
B1 replaces the echo with the agent loop.
"""

from telegram import Update
from telegram.ext import ContextTypes

HELP_TEXT = (
    "I'm the party agent. I'm still being built: for now I repeat what you write "
    "to me here in private chat.\n\n"
    "Commands:\n"
    "/start - say hello\n"
    "/help - this message"
)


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


async def echo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Repeat the text back. Registered for private chats only (see application.py)."""
    message = update.effective_message
    if message is None or not message.text:
        return
    await message.reply_text(message.text)
