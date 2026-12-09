"""One message -> the reply (agent/conversation.py), with a fake agent."""

import logging
from typing import Any, cast

import anthropic
import httpx2
import pytest
from anthropic.types import Usage

from eventer_agent.agent.conversation import (
    AI_TROUBLE,
    NOT_OPEN,
    PLANNER_TROUBLE,
    TELEGRAM_LIMIT,
    Conversation,
    Incoming,
    split_for_telegram,
)
from eventer_agent.agent.loop import Agent, AgentReply

pytestmark = pytest.mark.anyio

OWNER = 42
SECRET_TEXT = "my secret party plans"


class FakeAgent:
    def __init__(self, text: str = "Sure!", error: Exception | None = None) -> None:
        self.text = text
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def answer(self, **kwargs: Any) -> AgentReply:
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return AgentReply(
            text=self.text,
            stop="done",
            tool_calls=["list_my_events"],
            usage=[Usage(input_tokens=100, output_tokens=20, cache_read_input_tokens=80)],
        )


def _conversation(agent: FakeAgent) -> Conversation:
    return Conversation(cast(Agent, agent), eventer_token="etk_george", owner_telegram_id=OWNER)


def _from(user_id: int, text: str = "hi") -> Incoming:
    return Incoming(chat_id=10, user_id=user_id, name="George", text=text)


async def test_the_owner_gets_the_agents_answer_as_his_eventer_user() -> None:
    # Arrange
    agent = FakeAgent("Sure!")

    # Act
    replies = await _conversation(agent).reply_to(_from(OWNER, "my events?"))

    # Assert
    assert replies == ["Sure!"]
    assert agent.calls == [
        {"token": "etk_george", "name": "George", "history": [], "text": "my events?"}
    ]


@pytest.mark.parametrize("owner", [OWNER, None], ids=["someone_else", "no_owner_set"])
async def test_nobody_else_can_use_the_bot_yet(owner: int | None) -> None:
    """B1 acts as George's eventer user: a stranger must not reach it (or his API credit)."""
    # Arrange
    agent = FakeAgent()
    conversation = Conversation(
        cast(Agent, agent), eventer_token="etk_george", owner_telegram_id=owner
    )

    # Act
    replies = await conversation.reply_to(_from(99))

    # Assert - told their id (so the owner can find his), agent never called
    assert (replies, agent.calls) == ([NOT_OPEN.format(user_id=99)], [])


async def test_the_next_message_carries_the_previous_turn() -> None:
    # Arrange
    agent = FakeAgent("Party created.")
    conversation = _conversation(agent)
    await conversation.reply_to(_from(OWNER, "create a party"))

    # Act
    await conversation.reply_to(_from(OWNER, "make it Dec 31"))

    # Assert
    assert agent.calls[1]["history"] == [
        {"role": "user", "content": "create a party"},
        {"role": "assistant", "content": "Party created."},
    ]


async def test_reset_forgets_the_chat() -> None:
    # Arrange
    agent = FakeAgent()
    conversation = _conversation(agent)
    await conversation.reply_to(_from(OWNER, "first"))

    # Act
    conversation.reset(10)
    await conversation.reply_to(_from(OWNER, "second"))

    # Assert
    assert agent.calls[1]["history"] == []


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.test")),
            AI_TROUBLE,
        ),
        (ConnectionError("eventer-mcp is asleep"), PLANNER_TROUBLE),
    ],
    ids=["claude_api", "planner"],
)
async def test_failures_become_a_friendly_message_and_are_not_remembered(
    error: Exception, expected: str
) -> None:
    # Arrange
    agent = FakeAgent(error=error)
    conversation = _conversation(agent)

    # Act
    replies = await conversation.reply_to(_from(OWNER))

    # Assert
    assert (replies, conversation.history.messages(10)) == ([expected], [])


async def test_the_log_shows_what_was_done_but_never_the_message(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Arrange
    agent = FakeAgent("Here are your secret plans")

    # Act
    with caplog.at_level(logging.INFO):
        await _conversation(agent).reply_to(_from(OWNER, SECRET_TEXT))

    # Assert
    assert "tools=list_my_events" in caplog.text
    assert "cache_read=80" in caplog.text
    assert SECRET_TEXT not in caplog.text and "secret plans" not in caplog.text


def test_short_text_is_one_message() -> None:
    # Act + Assert
    assert split_for_telegram("hello") == ["hello"]


def test_long_text_is_cut_at_line_breaks_under_the_limit() -> None:
    # Arrange
    lines = [f"line {n} " + "x" * 50 for n in range(200)]

    # Act
    parts = split_for_telegram("\n".join(lines))

    # Assert - nothing lost, every part fits, cuts on whole lines
    assert len(parts) > 1
    assert all(len(part) <= TELEGRAM_LIMIT for part in parts)
    assert "\n".join(parts).split("\n") == lines


def test_a_line_longer_than_the_limit_is_cut_hard() -> None:
    # Act
    parts = split_for_telegram("y" * (TELEGRAM_LIMIT + 10))

    # Assert
    assert [len(part) for part in parts] == [TELEGRAM_LIMIT, 10]
