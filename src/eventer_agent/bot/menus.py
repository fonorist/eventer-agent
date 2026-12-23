"""What Telegram's ☰ Menu lists, per person (bot/application.py sets the defaults and the
owner's at startup; bot/handlers.py a host's when the bot first sees them hosting)."""

from telegram import BotCommand

from eventer_agent.agent.texts import TEXTS, Lang


def menu_commands(
    lang: Lang, *, owner: bool = False, host: bool = False, music: bool = False
) -> list[BotCommand]:
    """/start brings the buttons back (the keyboard). /newevent + /invite for the owner and
    anyone hosting an event (George, 2026-12-22: in the menu, not as keyboard buttons).
    Guests don't see /reset (they rarely need it; typed, it still works); the owner does,
    and /spotify when the bot has `music`."""
    texts = TEXTS[lang]
    commands = [BotCommand("start", texts.cmd_start), BotCommand("help", texts.cmd_help)]
    if owner or host:
        commands += [
            BotCommand("newevent", texts.cmd_new_event),
            BotCommand("invite", texts.cmd_invite),
        ]
    if owner:
        commands.append(BotCommand("reset", texts.cmd_reset))
    commands.append(BotCommand("whatsnew", texts.cmd_whatsnew))
    commands.append(BotCommand("forget", texts.cmd_forget))
    if owner and music:
        commands.append(BotCommand("spotify", texts.cmd_spotify))
    return commands
