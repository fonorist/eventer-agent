"""One message -> the reply (agent/conversation.py), with a fake agent."""

import logging
from typing import Any, cast

import anthropic
import anyio
import httpx2
import pytest
from anthropic.types import Usage
from mcp import MCPError
from pytest_check import check

from eventer_agent.agent.conversation import (
    AI_TROUBLE,
    ALREADY_DONE,
    MAYBE_DONE,
    NOT_OPEN,
    OUR_BUG,
    PLANNER_TROUBLE,
    TOO_SLOW,
    Conversation,
    Incoming,
)
from eventer_agent.agent.loop import Agent, AgentReply, Progress

pytestmark = pytest.mark.anyio

OWNER = 42
SECRET_TEXT = "my secret party plans"
SECRET_VALUE = "secret-tool-argument-123"


class FakeAgent:
    """Answers with `text`; or does `changes` and then raises `error` / hangs."""

    def __init__(
        self,
        text: str = "Sure!",
        *,
        error: Exception | None = None,
        changes: tuple[str, ...] = (),
        in_flight: str | None = None,
        hang: bool = False,
    ) -> None:
        self.text = text
        self.error = error
        self.changes = changes
        self.in_flight = in_flight
        self.hang = hang
        self.calls: list[dict[str, Any]] = []

    async def answer(self, *, progress: Progress, **kwargs: Any) -> AgentReply:
        self.calls.append(kwargs)
        progress.tool_calls.extend(["list_my_events", *self.changes])
        progress.changes.extend(self.changes)
        progress.in_flight = self.in_flight
        if self.hang:
            await anyio.sleep(60)
        if self.error:
            raise self.error
        return AgentReply(
            text=self.text,
            stop="done",
            usage=[
                Usage(
                    input_tokens=100,
                    output_tokens=20,
                    cache_read_input_tokens=80,
                    cache_creation_input_tokens=7,
                )
            ],
        )


def _conversation(agent: FakeAgent, **kwargs: Any) -> Conversation:
    return Conversation(
        cast(Agent, agent), eventer_token="etk_george", owner_telegram_id=OWNER, **kwargs
    )


def _from(user_id: int, text: str = "hi") -> Incoming:
    return Incoming(chat_id=10, user_id=user_id, name="George", text=text)


async def test_the_owner_gets_the_agents_answer_as_his_eventer_user() -> None:
    # Arrange
    agent = FakeAgent("Sure!")

    # Act
    reply = await _conversation(agent).reply_to(_from(OWNER, "my events?"))

    # Assert
    assert (reply, agent.calls) == (
        "Sure!",
        [{"token": "etk_george", "name": "George", "history": [], "text": "my events?"}],
    )


@pytest.mark.parametrize("owner", [OWNER, None], ids=["someone_else", "no_owner_set"])
async def test_nobody_else_can_use_the_bot_yet(owner: int | None) -> None:
    """B1 acts as George's eventer user: a stranger must not reach it (or his API credit)."""
    # Arrange
    agent = FakeAgent()
    conversation = Conversation(
        cast(Agent, agent), eventer_token="etk_george", owner_telegram_id=owner
    )

    # Act
    reply = await conversation.reply_to(_from(99))

    # Assert - told their id (so the owner can find his), agent never called
    assert (reply, agent.calls) == (NOT_OPEN.format(user_id=99), [])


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
            anthropic.APIConnectionError(request=httpx2.Request("POST", "https://a.test")),
            AI_TROUBLE,
        ),
        (httpx2.ConnectError("refused"), PLANNER_TROUBLE),
        (MCPError(code=-32603, message="server error"), PLANNER_TROUBLE),
        (ConnectionRefusedError("eventer-mcp is asleep"), PLANNER_TROUBLE),
        (anyio.BrokenResourceError(), PLANNER_TROUBLE),
        (anyio.ClosedResourceError(), PLANNER_TROUBLE),
        (anyio.EndOfStream(), PLANNER_TROUBLE),
        (TimeoutError(), TOO_SLOW),
        (KeyError("a bug in our code"), OUR_BUG),
    ],
    ids=["claude_api", "http", "mcp", "os", "broken", "closed", "eof", "timeout", "our_bug"],
)
async def test_each_failure_gets_its_own_message_and_is_not_remembered(
    error: Exception, expected: str
) -> None:
    # Arrange
    conversation = _conversation(FakeAgent(error=error))

    # Act
    reply = await conversation.reply_to(_from(OWNER))

    # Assert - nothing was changed, so "try again" is safe and there's nothing to remember
    assert (reply, conversation.history.messages(10)) == (expected, [])


async def test_a_failure_after_changes_says_what_was_done_and_remembers_it() -> None:
    # Arrange
    agent = FakeAgent(
        error=httpx2.ConnectError("refused"), changes=("create_event", "add_item", "add_item")
    )
    conversation = _conversation(agent)

    # Act
    reply = await conversation.reply_to(_from(OWNER, "party + 2 items"))

    # Assert
    done = ALREADY_DONE.format(done="create event, add item (2x)")
    expected = f"{PLANNER_TROUBLE}\n\n{done}"
    assert (reply, conversation.history.messages(10)) == (
        expected,
        [
            {"role": "user", "content": "party + 2 items"},
            {"role": "assistant", "content": expected},
        ],
    )


async def test_an_answer_that_takes_too_long_is_stopped() -> None:
    # Arrange - the agent made a change, then hangs
    conversation = _conversation(
        FakeAgent(hang=True, changes=("create_event",)), answer_timeout=0.05
    )

    # Act
    reply = await conversation.reply_to(_from(OWNER))

    # Assert - stopped by the time limit, and still says what was done
    assert reply == f"{TOO_SLOW}\n\n{ALREADY_DONE.format(done='create event')}"


async def test_a_failure_is_logged_by_type_and_place_never_by_its_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An error's message can carry tool arguments or results (private)."""
    # Arrange
    conversation = _conversation(FakeAgent(error=ValueError(SECRET_VALUE), changes=("add_item",)))

    # Act
    with caplog.at_level(logging.INFO):
        await conversation.reply_to(_from(OWNER, SECRET_TEXT))

    # Assert
    with check:
        assert "error=ValueError at conversation.py:" in caplog.text  # our frame, not the test's
    with check:
        assert "changes=add_item" in caplog.text
    with check:
        assert SECRET_VALUE not in caplog.text and SECRET_TEXT not in caplog.text
    with check:
        assert "Traceback" not in caplog.text


async def test_an_answer_is_logged_with_what_was_done_but_never_the_message(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Arrange
    agent = FakeAgent("Here are your secret plans")

    # Act
    with caplog.at_level(logging.INFO):
        await _conversation(agent).reply_to(_from(OWNER, SECRET_TEXT))

    # Assert
    with check:
        assert "tools=list_my_events" in caplog.text
    with check:
        assert "cache_read=80 cache_write=7" in caplog.text
    with check:
        assert SECRET_TEXT not in caplog.text and "secret plans" not in caplog.text


async def test_a_call_broken_off_midway_says_it_may_have_happened() -> None:
    # Arrange - one change done, the next one was sent when the connection dropped
    agent = FakeAgent(
        error=httpx2.ReadTimeout("no answer"), changes=("create_event",), in_flight="add_item"
    )
    conversation = _conversation(agent)

    # Act
    reply = await conversation.reply_to(_from(OWNER))

    # Assert
    done = ALREADY_DONE.format(done="create event")
    maybe = MAYBE_DONE.format(doing="add item")
    assert (reply, conversation.history.messages(10)[-1]["content"]) == (
        f"{PLANNER_TROUBLE}\n\n{done}\n\n{maybe}",
        f"{PLANNER_TROUBLE}\n\n{done}\n\n{maybe}",
    )


async def test_only_a_call_in_flight_is_still_reported() -> None:
    # Arrange
    conversation = _conversation(FakeAgent(error=TimeoutError(), in_flight="create_event"))

    # Act
    reply = await conversation.reply_to(_from(OWNER))

    # Assert
    assert reply == f"{TOO_SLOW}\n\n{MAYBE_DONE.format(doing='create event')}"
