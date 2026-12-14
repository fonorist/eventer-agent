"""Builds the python-telegram-bot Application: the token, which handler gets which update,
and the front desk the handlers share (in bot_data)."""

from telegram.ext import Application, CallbackQueryHandler, CommandHandler, MessageHandler, filters

from eventer_agent.bot import handlers
from eventer_agent.front import Front

# A NEW plain-text message in a private chat, not a /command. Edits are ignored: Telegram
# sends an edited message as a new update, and answering it again could repeat an action
# ("add 3 wines" twice). Groups are left alone until B3 (with privacy mode ON the bot only
# sees commands and mentions there anyway).
PRIVATE_TEXT = (
    filters.UpdateType.MESSAGE & filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE
)
# Signing up, joining and /forget only happen in a private chat: never in front of a group.
PRIVATE = filters.ChatType.PRIVATE


def build_application(telegram_token: str, front: Front) -> Application:
    app = Application.builder().token(telegram_token).build()
    app.bot_data[handlers.FRONT] = front
    app.add_handler(CommandHandler("start", handlers.start, filters=PRIVATE))
    app.add_handler(CommandHandler("help", handlers.help_command))
    # /reset in a group (who may restart the group's memory?) is B3's decision.
    app.add_handler(CommandHandler("reset", handlers.reset, filters=PRIVATE))
    app.add_handler(CommandHandler("forget", handlers.forget, filters=PRIVATE))
    app.add_handler(CallbackQueryHandler(handlers.tapped, pattern=handlers.TAPS))
    app.add_handler(MessageHandler(PRIVATE_TEXT, handlers.chat))
    app.add_error_handler(handlers.on_error)
    return app
