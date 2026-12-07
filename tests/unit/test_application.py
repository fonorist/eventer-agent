"""Which update goes to which handler (bot/application.py). No network: nothing is started."""

from typing import Any

import pytest
from telegram import Chat, Message, MessageEntity, Update, User
from telegram.ext import CommandHandler, MessageHandler

from eventer_agent.bot import handlers
from eventer_agent.bot.application import PRIVATE_TEXT, build_application
from eventer_agent.config import Settings

SETTINGS = Settings(telegram_bot_token="123456:test-token")
DANA = User(id=1, first_name="Dana", is_bot=False)


def _text_update(text: str, chat_type: str) -> Update:
    """Like Telegram sends it: a /command comes with a bot_command entity."""
    chat = Chat(id=10, type=chat_type)
    entities = (
        [MessageEntity(type=MessageEntity.BOT_COMMAND, offset=0, length=len(text.split()[0]))]
        if text.startswith("/")
        else []
    )
    message = Message(
        message_id=1,
        date=None,  # type: ignore[arg-type]  # not used by the filters
        chat=chat,
        from_user=DANA,
        text=text,
        entities=entities,
    )
    return Update(update_id=1, message=message)


def test_commands_and_echo_are_registered() -> None:
    # Act
    app = build_application(SETTINGS)

    # Assert
    registered: list[Any] = app.handlers[0]
    commands = {
        command: h.callback
        for h in registered
        if isinstance(h, CommandHandler)
        for command in h.commands
    }
    echoes = [h for h in registered if isinstance(h, MessageHandler)]
    assert commands == {"start": handlers.start, "help": handlers.help_command}
    assert [h.callback for h in echoes] == [handlers.echo]


@pytest.mark.parametrize(
    ("text", "chat_type", "expected"),
    [
        ("hello", Chat.PRIVATE, True),
        ("hello", Chat.GROUP, False),
        ("hello", Chat.SUPERGROUP, False),
        ("/start", Chat.PRIVATE, False),
    ],
    ids=["private_text", "group", "supergroup", "command"],
)
def test_echo_only_answers_plain_text_in_private_chats(
    text: str, chat_type: str, expected: bool
) -> None:
    # Arrange
    update = _text_update(text, chat_type)

    # Act
    matches = bool(PRIVATE_TEXT.check_update(update))

    # Assert
    assert matches is expected
