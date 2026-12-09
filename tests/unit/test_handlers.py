"""The Telegram handlers. Telegram and the conversation are faked - no network."""

from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import ContextTypes

from eventer_agent.agent.conversation import Incoming
from eventer_agent.bot import handlers

pytestmark = pytest.mark.anyio


class FakeConversation:
    def __init__(self, replies: list[str]) -> None:
        self.replies = replies
        self.received: list[Incoming] = []
        self.reset_chats: list[int] = []

    async def reply_to(self, incoming: Incoming) -> list[str]:
        self.received.append(incoming)
        return self.replies

    def reset(self, chat_id: int) -> None:
        self.reset_chats.append(chat_id)


def _update(text: str | None = "hi", first_name: str | None = "Dana") -> tuple[Update, AsyncMock]:
    """A fake Update with just the fields the handlers read; returns it + its reply_text mock."""
    reply = AsyncMock()
    message = SimpleNamespace(text=text, chat_id=10, reply_text=reply)
    user = None if first_name is None else SimpleNamespace(id=7, first_name=first_name)
    fake: Any = SimpleNamespace(effective_message=message, effective_user=user)
    return cast(Update, fake), reply


def _context(conversation: FakeConversation | None = None) -> tuple[Any, AsyncMock]:
    send_action = AsyncMock()
    fake: Any = SimpleNamespace(
        bot_data={handlers.CONVERSATION: conversation or FakeConversation([])},
        bot=SimpleNamespace(send_chat_action=send_action),
    )
    return cast(ContextTypes.DEFAULT_TYPE, fake), send_action


def _no_message_update() -> Update:
    fake: Any = SimpleNamespace(effective_message=None, effective_user=None)
    return cast(Update, fake)


async def test_chat_passes_the_message_on_and_sends_every_reply_part() -> None:
    # Arrange
    conversation = FakeConversation(["part 1", "part 2"])
    context, send_action = _context(conversation)
    update, reply = _update("I'll bring wine")

    # Act
    await handlers.chat(update, context)

    # Assert
    assert conversation.received == [
        Incoming(chat_id=10, user_id=7, name="Dana", text="I'll bring wine")
    ]
    assert [c.args for c in reply.await_args_list] == [("part 1",), ("part 2",)]
    send_action.assert_awaited_once_with(chat_id=10, action=ChatAction.TYPING)


async def test_chat_ignores_a_message_without_text() -> None:
    # Arrange - e.g. a sticker (photos come in B7)
    conversation = FakeConversation(["never"])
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
    conversation = FakeConversation([])
    update, reply = _update()

    # Act
    await handlers.reset(update, _context(conversation)[0])

    # Assert
    assert conversation.reset_chats == [10]
    reply.assert_awaited_once()


@pytest.mark.parametrize(
    "handler", [handlers.start, handlers.help_command, handlers.reset, handlers.chat]
)
async def test_updates_without_a_message_are_ignored(handler: Any) -> None:
    # Act + Assert - no crash, nothing to answer
    await handler(_no_message_update(), _context()[0])
