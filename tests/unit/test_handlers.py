"""The B0 handlers: /start, /help, echo. Telegram is faked - no network."""

from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from telegram import Update
from telegram.ext import ContextTypes

from eventer_agent.bot import handlers

pytestmark = pytest.mark.anyio

CONTEXT = cast(ContextTypes.DEFAULT_TYPE, None)  # the B0 handlers don't use it


def _update(text: str | None = "hi", first_name: str | None = "Dana") -> tuple[Update, AsyncMock]:
    """A fake Update with just the fields the handlers read; returns it + its reply_text mock."""
    reply = AsyncMock()
    message = SimpleNamespace(text=text, reply_text=reply)
    user = None if first_name is None else SimpleNamespace(first_name=first_name)
    fake: Any = SimpleNamespace(effective_message=message, effective_user=user)
    return cast(Update, fake), reply


def _no_message_update() -> Update:
    fake: Any = SimpleNamespace(effective_message=None, effective_user=None)
    return cast(Update, fake)


async def test_echo_repeats_the_text() -> None:
    # Arrange
    update, reply = _update("I'll bring wine")

    # Act
    await handlers.echo(update, CONTEXT)

    # Assert
    reply.assert_awaited_once_with("I'll bring wine")


async def test_echo_ignores_a_message_without_text() -> None:
    # Arrange - e.g. a sticker or a photo
    update, reply = _update(text=None)

    # Act
    await handlers.echo(update, CONTEXT)

    # Assert
    reply.assert_not_awaited()


async def test_start_greets_by_first_name_and_explains() -> None:
    # Arrange
    update, reply = _update(first_name="Dana")

    # Act
    await handlers.start(update, CONTEXT)

    # Assert
    reply.assert_awaited_once_with(f"Hi Dana! {handlers.HELP_TEXT}")


async def test_start_without_a_user_still_answers() -> None:
    # Arrange - channel posts have no user
    update, reply = _update(first_name=None)

    # Act
    await handlers.start(update, CONTEXT)

    # Assert
    reply.assert_awaited_once_with(f"Hi there! {handlers.HELP_TEXT}")


async def test_help_lists_the_commands() -> None:
    # Arrange
    update, reply = _update()

    # Act
    await handlers.help_command(update, CONTEXT)

    # Assert
    reply.assert_awaited_once_with(handlers.HELP_TEXT)


@pytest.mark.parametrize("handler", [handlers.start, handlers.help_command, handlers.echo])
async def test_updates_without_a_message_are_ignored(handler: Any) -> None:
    # Act + Assert - no crash, nothing to answer
    await handler(_no_message_update(), CONTEXT)
