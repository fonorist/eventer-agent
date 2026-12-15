"""Several people at once (B5 part 1): different chats run in parallel, one chat's
messages and taps run one after another. Against the real eventer-mcp and a temp bot
database; Claude is scripted, and some steps wait for a signal so the overlap is real.
"""

from collections.abc import Awaitable, Callable
from typing import Any

import anyio
import pytest
from anthropic.types import Message
from pytest_check import check
from sqlalchemy import Engine

from eventer_agent.agent.texts import EN
from eventer_agent.bot.application import build_application
from eventer_agent.bot.updates import ChatOrderedProcessor
from eventer_agent.front import FORGET_BUTTON_SECONDS, Reply
from eventer_agent.gateway.admin import AdminClient
from eventer_agent.gateway.mcp_client import McpGateway
from tests.fakes import ScriptedClaude, message, says, text
from tests.integration.test_join import DANA, OWNER, _desk, _sign_up, _visitor

pytestmark = pytest.mark.anyio


def _waits_for(gate: anyio.Event, answer: str) -> Callable[[dict[str, Any]], Awaitable[Message]]:
    """A Claude call that only answers once `gate` is set (a slow answer)."""

    async def wait() -> Message:
        await gate.wait()
        return message(text(answer))

    return lambda request: wait()


async def _until(condition: Callable[[], bool]) -> None:
    with anyio.fail_after(5):
        while not condition():
            await anyio.sleep(0.01)


async def test_a_slow_answer_doesnt_hold_up_another_chat(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """Before: one 3-minute answer blocked every other update, guests signing up too."""
    # Arrange - George's answer is slow; Dana writes while it's still running
    gate = anyio.Event()
    claude = ScriptedClaude([_waits_for(gate, "George, done.")])
    desk = _desk(agent_db, admin, gateway, claude)
    await _sign_up(desk, OWNER, "George")
    replies: dict[str, Reply] = {}

    async def george() -> None:
        replies["george"] = await desk.front.on_text(_visitor(OWNER, "George"), "plan it all")

    async def stranger_signs_up() -> None:
        replies["dana"] = await desk.front.on_start(_visitor(DANA), None)

    # Act
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(george)
        await _until(lambda: len(claude.requests) == 1)  # George's answer is running
        tasks.start_soon(stranger_signs_up)
        await _until(lambda: "dana" in replies)
        george_done_before_dana = "george" in replies
        gate.set()

    # Assert - Dana got her answer while George's was still running
    with check:
        assert george_done_before_dana is False
    with check:
        assert replies == {
            "dana": Reply(EN.not_open.format(user_id=DANA)),
            "george": Reply("George, done."),
        }


async def test_two_messages_in_one_chat_are_answered_in_order(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """The second message must see the first one's turn in its history - and must not
    start before the first is saved."""
    # Arrange
    gate = anyio.Event()
    claude = ScriptedClaude([_waits_for(gate, "Party created."), says("Made it Dec 31.")])
    desk = _desk(agent_db, admin, gateway, claude)
    await _sign_up(desk, OWNER, "George")
    george = _visitor(OWNER, "George")

    # Act - "make it Dec 31" sent while "create a party" is still being answered
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(desk.front.on_text, george, "create a party")
        await _until(lambda: len(claude.requests) == 1)
        tasks.start_soon(desk.front.on_text, george, "make it Dec 31")
        await anyio.sleep(0.2)
        second_started_early = len(claude.requests) > 1
        gate.set()

    # Assert - waited, then saw the first turn
    second = claude.requests[1]["messages"]
    with check:
        assert second_started_early is False
    with check:
        assert [m["role"] for m in second] == ["user", "assistant", "user"]
    with check:
        assert second[1] == {"role": "assistant", "content": "Party created."}


async def test_two_quick_yes_taps_sign_up_once(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """Without the chat lock both taps would create an eventer user, and the second
    account save would fail."""
    # Arrange
    desk = _desk(agent_db, admin, gateway)
    george = _visitor(OWNER, "George")
    await desk.front.on_start(george, None)
    asked = await desk.front.on_text(george, "Georgy")
    proposal = asked.confirm_name or 0
    replies: list[Reply] = []

    async def tap() -> None:
        replies.append(await desk.front.on_name_confirmed(george, proposal))

    # Act - the same button tapped twice at once
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(tap)
        tasks.start_soon(tap)

    # Assert - one sign-up; the second tap just says hello
    with check:
        assert sorted(reply.text for reply in replies) == sorted(
            [EN.welcome_owner.format(name="Georgy"), EN.hello.format(name="Georgy")]
        )
    with check:
        assert await desk.accounts.signup_of(OWNER) is None


def test_the_bot_runs_updates_through_the_chat_ordered_processor() -> None:
    # Act
    app = build_application("123456:test-token", object())  # type: ignore[arg-type]

    # Assert
    assert isinstance(app.update_processor, ChatOrderedProcessor)


async def test_a_forget_tap_made_in_time_counts_even_after_waiting_for_an_answer(
    agent_db: Engine, admin: AdminClient, gateway: McpGateway
) -> None:
    """Review finding: the age used to be checked after waiting for the chat, so a tap at
    9:59 behind a running answer got "too old"."""
    # Arrange - George asked /forget; an answer of his is running when he taps at 9:59
    gate = anyio.Event()
    clock = [1_797_000_000.0]
    claude = ScriptedClaude([_waits_for(gate, "Done.")])
    desk = _desk(agent_db, admin, gateway, claude, now=lambda: clock[0])
    await _sign_up(desk, OWNER, "George")
    george = _visitor(OWNER, "George")
    asked = desk.front.on_forget(george)
    replies: dict[str, Reply] = {}

    async def tap() -> None:
        replies["tap"] = await desk.front.on_forget_confirmed(george, asked.confirm_forget or 0)

    # Act
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(desk.front.on_text, george, "plan it")
        await _until(lambda: len(claude.requests) == 1)
        clock[0] += FORGET_BUTTON_SECONDS - 1  # tapped just in time
        tasks.start_soon(tap)
        await anyio.sleep(0.05)
        clock[0] += 120  # the answer takes two more minutes
        gate.set()

    # Assert
    assert replies["tap"] == Reply(EN.forgotten, remove_keyboard=True)
