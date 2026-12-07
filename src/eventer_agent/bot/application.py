"""Builds the python-telegram-bot Application: the token plus which handler gets which update."""

from telegram.ext import Application, CommandHandler, MessageHandler, filters

from eventer_agent.bot import handlers
from eventer_agent.config import Settings

# Plain text in a private chat, not a /command. Groups are left alone until B3
# (with privacy mode ON the bot only sees commands and mentions there anyway).
PRIVATE_TEXT = filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE


def build_application(settings: Settings) -> Application:
    app = Application.builder().token(settings.telegram_bot_token).build()
    app.add_handler(CommandHandler("start", handlers.start))
    app.add_handler(CommandHandler("help", handlers.help_command))
    app.add_handler(MessageHandler(PRIVATE_TEXT, handlers.echo))
    return app
