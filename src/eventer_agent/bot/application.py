"""Builds the python-telegram-bot Application: the token, which handler gets which update,
and the Conversation the handlers share (in bot_data)."""

from telegram.ext import Application, CommandHandler, MessageHandler, filters

from eventer_agent.agent.conversation import Conversation
from eventer_agent.bot import handlers

# A NEW plain-text message in a private chat, not a /command. Edits are ignored: Telegram
# sends an edited message as a new update, and answering it again could repeat an action
# ("add 3 wines" twice). Groups are left alone until B3 (with privacy mode ON the bot only
# sees commands and mentions there anyway).
PRIVATE_TEXT = (
    filters.UpdateType.MESSAGE & filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE
)


def build_application(telegram_token: str, conversation: Conversation) -> Application:
    app = Application.builder().token(telegram_token).build()
    app.bot_data[handlers.CONVERSATION] = conversation
    app.add_handler(CommandHandler("start", handlers.start))
    app.add_handler(CommandHandler("help", handlers.help_command))
    app.add_handler(CommandHandler("reset", handlers.reset))
    app.add_handler(MessageHandler(PRIVATE_TEXT, handlers.chat))
    app.add_error_handler(handlers.on_error)
    return app
