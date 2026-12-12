"""The Telegram handlers. Telegram and the conversation are faked - no network."""

import asyncio
import logging
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from pytest_check import check
from telegram import Update
from telegram.constants import ChatAction
from telegram.error import NetworkError
from telegram.ext import ContextTypes

from eventer_agent.agent.conversation import Incoming
from eventer_agent.agent.texts import EN, RU
from eventer_agent.bot import handlers

pytestmark = pytest.mark.anyio


class FakeConversation:
    def __init__(self, reply: str = "") -> None:
        self.reply = reply
        self.received: list[Incoming] = []
        self.reset_chats: list[int] = []

    async def reply_to(self, incoming: Incoming) -> str:
        self.received.append(incoming)
        return self.reply

    def reset(self, chat_id: int) -> None:
        self.reset_chats.append(chat_id)


def _update(
    text: str | None = "hi", first_name: str | None = "Dana", language_code: str | None = None
) -> tuple[Update, AsyncMock]:
    """A fake Update with just the fields the handlers read; returns it + its reply_text mock."""
    reply = AsyncMock()
    message = SimpleNamespace(text=text, chat_id=10, reply_text=reply)
    user = (
        None
        if first_name is None
        else SimpleNamespace(id=7, first_name=first_name, language_code=language_code)
    )
    fake: Any = SimpleNamespace(effective_message=message, effective_user=user)
    return cast(Update, fake), reply


def _context(conversation: FakeConversation | None = None) -> tuple[Any, AsyncMock]:
    send_action = AsyncMock()
    fake: Any = SimpleNamespace(
        bot_data={handlers.CONVERSATION: conversation or FakeConversation()},
        bot=SimpleNamespace(send_chat_action=send_action),
    )
    return cast(ContextTypes.DEFAULT_TYPE, fake), send_action


def _no_message_update() -> Update:
    fake: Any = SimpleNamespace(effective_message=None, effective_user=None)
    return cast(Update, fake)


async def test_chat_passes_the_message_on_and_sends_the_reply() -> None:
    # Arrange
    conversation = FakeConversation("Sure, wine is yours.")
    context, send_action = _context(conversation)
    update, reply = _update("אני מביאה יין", language_code="he")

    # Act
    await handlers.chat(update, context)

    # Assert
    with check:
        assert conversation.received == [
            Incoming(chat_id=10, user_id=7, name="Dana", text="אני מביאה יין", lang="he")
        ]
    with check:
        assert [c.args for c in reply.await_args_list] == [("Sure, wine is yours.",)]
    with check:
        send_action.assert_awaited_with(chat_id=10, action=ChatAction.TYPING)


async def test_a_long_reply_goes_out_in_several_messages() -> None:
    # Arrange
    conversation = FakeConversation("x" * 5000)
    update, reply = _update()

    # Act
    await handlers.chat(update, _context(conversation)[0])

    # Assert
    assert [len(c.args[0]) for c in reply.await_args_list] == [4096, 904]


async def test_chat_ignores_a_message_without_text() -> None:
    # Arrange - e.g. a sticker (photos come in B7)
    conversation = FakeConversation("never")
    context, _ = _context(conversation)
    update, reply = _update(text=None)

    # Act
    await handlers.chat(update, context)

    # Assert
    assert (conversation.received, reply.await_count) == ([], 0)


async def test_start_greets_by_first_name_and_explains() -> None:
    # Arrange
    update, reply = _update(first_name="Dana")

    # Act
    await handlers.start(update, _context()[0])

    # Assert
    reply.assert_awaited_once_with(f"Hi Dana! {handlers.HELP_TEXT}")


async def test_start_without_a_user_still_answers() -> None:
    # Arrange - channel posts have no user
    update, reply = _update(first_name=None)

    # Act
    await handlers.start(update, _context()[0])

    # Assert
    reply.assert_awaited_once_with(f"Hi there! {handlers.HELP_TEXT}")


async def test_help_lists_the_commands() -> None:
    # Arrange
    update, reply = _update()

    # Act
    await handlers.help_command(update, _context()[0])

    # Assert
    reply.assert_awaited_once_with(handlers.HELP_TEXT)


async def test_reset_forgets_this_chat() -> None:
    # Arrange
    conversation = FakeConversation()
    update, reply = _update()

    # Act
    await handlers.reset(update, _context(conversation)[0])

    # Assert
    assert (conversation.reset_chats, reply.await_args_list[0].args) == ([10], (EN.reset_done,))


async def test_the_language_follows_the_message_not_only_the_app() -> None:
    # Arrange - Russian text from a Telegram app set to Hebrew
    conversation = FakeConversation("ok")
    update, _ = _update("что купить?", language_code="he")

    # Act
    await handlers.chat(update, _context(conversation)[0])

    # Assert
    assert conversation.received[0].lang == "ru"


async def test_reset_answers_in_the_persons_language() -> None:
    # Arrange
    update, reply = _update(language_code="ru")

    # Act
    await handlers.reset(update, _context()[0])

    # Assert
    reply.assert_awaited_once_with(RU.reset_done)


@pytest.mark.parametrize(
    "handler", [handlers.start, handlers.help_command, handlers.reset, handlers.chat]
)
async def test_updates_without_a_message_are_ignored(handler: Any) -> None:
    # Act + Assert - no crash, nothing to answer
    await handler(_no_message_update(), _context()[0])


async def test_typing_is_shown_again_and_again_until_the_block_ends() -> None:
    # Arrange
    send_action = AsyncMock()
    bot: Any = SimpleNamespace(send_chat_action=send_action)

    # Act
    async with handlers.keep_typing(bot, 10, every=0.01):
        await asyncio.sleep(0.05)
    sent_inside = send_action.await_count
    await asyncio.sleep(0.03)

    # Assert - several while running, none after the block ended
    assert (sent_inside >= 3, send_action.await_count == sent_inside) == (True, True)


async def test_a_failed_typing_action_never_breaks_the_answer() -> None:
    # Arrange
    bot: Any = SimpleNamespace(send_chat_action=AsyncMock(side_effect=NetworkError("down")))

    # Act + Assert - no exception escapes
    async with handlers.keep_typing(bot, 10, every=0.01):
        await asyncio.sleep(0.03)


async def test_unhandled_errors_are_logged_by_type_only(caplog: pytest.LogCaptureFixture) -> None:
    # Arrange
    context: Any = SimpleNamespace(error=ValueError("secret message text"))
    update = Update(update_id=77)

    # Act
    with caplog.at_level(logging.ERROR):
        await handlers.on_error(update, context)

    # Assert
    assert (
        "error=ValueError update_id=77" in caplog.text,
        "secret message text" in caplog.text,
    ) == (True, False)
