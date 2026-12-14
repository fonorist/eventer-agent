"""bot/updates.py: chats in parallel, each chat in order, at most one waiting per chat.
Real Telegram Update objects; the handler coroutines are stand-ins that record when they
start and finish."""

from typing import Any

import anyio
import pytest
from pytest_check import check
from telegram import CallbackQuery, Chat, Message, Update, User

from eventer_agent.agent.texts import EN, RU
from eventer_agent.bot.updates import ChatOrderedProcessor

pytestmark = pytest.mark.anyio

DANA = User(id=7, first_name="Dana", is_bot=False)


class FakeBot:
    """What Message.reply_text / CallbackQuery.answer call, recorded."""

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.answered: list[str] = []

    async def send_message(self, chat_id: int, text: str, **kwargs: Any) -> None:
        self.sent.append(text)

    async def answer_callback_query(self, callback_query_id: str, text: str, **kwargs: Any) -> None:
        self.answered.append(text)


_ids = iter(range(1, 10_000))


def _update(chat_id: int, text: str = "hi", bot: FakeBot | None = None) -> Update:
    message = Message(
        message_id=next(_ids),
        date=None,  # type: ignore[arg-type]
        chat=Chat(id=chat_id, type=Chat.PRIVATE),
        from_user=DANA,
        text=text,
    )
    message.set_bot(bot or FakeBot())  # type: ignore[arg-type]
    return Update(update_id=next(_ids), message=message)


async def _until(condition: Any) -> None:
    with anyio.fail_after(5):
        while not condition():
            await anyio.sleep(0.01)


async def test_a_chat_keeps_its_order_even_if_the_first_handler_starts_slowly() -> None:
    """Review finding: the handler awaits "typing…" before the front desk; if the first
    message's typing call is slower, the second used to overtake it."""
    # Arrange
    processor = ChatOrderedProcessor()
    started: list[str] = []

    async def handler(name: str, slow_start: float) -> None:
        await anyio.sleep(slow_start)  # e.g. send_chat_action taking its time
        started.append(name)

    # Act - "add wine" (slow typing call), then "and 3 beers" (fast)
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(processor.process_update, _update(1), handler("add wine", 0.2))
        tasks.start_soon(processor.process_update, _update(1), handler("and 3 beers", 0.0))

    # Assert
    assert started == ["add wine", "and 3 beers"]


async def test_a_message_waiting_for_its_chat_holds_no_slot_for_others() -> None:
    """Review finding: python-telegram-bot's limit was held while waiting for the chat, so
    one person's queued messages blocked everybody."""
    # Arrange - room for 2 answers; chat 1 has one slow answer and one waiting
    processor = ChatOrderedProcessor(max_answers=2)
    gate = anyio.Event()
    done: list[str] = []

    async def slow(name: str) -> None:
        await gate.wait()
        done.append(name)

    async def quick(name: str) -> None:
        done.append(name)

    # Act
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(processor.process_update, _update(1), slow("chat 1: first"))
        tasks.start_soon(processor.process_update, _update(1), quick("chat 1: second"))
        tasks.start_soon(processor.process_update, _update(2), quick("chat 2"))
        await _until(lambda: "chat 2" in done)
        before_release = list(done)
        gate.set()

    # Assert - chat 2 was answered while chat 1's first answer was still running
    with check:
        assert before_release == ["chat 2"]
    with check:
        assert done == ["chat 2", "chat 1: first", "chat 1: second"]


async def test_a_third_message_while_two_are_in_line_gets_one_moment() -> None:
    # Arrange
    processor = ChatOrderedProcessor()
    gate = anyio.Event()
    ran: list[str] = []
    bot = FakeBot()

    async def handler(name: str) -> None:
        if name == "first":
            await gate.wait()
        ran.append(name)

    third = handler("third")

    # Act
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(processor.process_update, _update(1, bot=bot), handler("first"))
        tasks.start_soon(processor.process_update, _update(1, bot=bot), handler("second"))
        await anyio.sleep(0.05)
        with anyio.move_on_after(1):  # without the cap this would wait in line forever
            await processor.process_update(_update(1, "and another", bot=bot), third)
        gate.set()

    # Assert - not answered (and not left un-awaited), told so at once, the others went on
    with check:
        assert ran == ["first", "second"]
    with check:
        assert bot.sent == [EN.busy]
    with check:
        assert third.cr_frame is None  # closed: no "never awaited" warning


async def test_one_moment_is_in_the_persons_language() -> None:
    # Arrange
    processor = ChatOrderedProcessor(max_per_chat=0)
    bot = FakeBot()

    # Act
    await processor.process_update(_update(1, "привет", bot=bot), anyio.sleep(0))

    # Assert
    assert bot.sent == [RU.busy]


async def test_a_tap_over_the_limit_gets_one_moment_as_a_popup() -> None:
    # Arrange
    processor = ChatOrderedProcessor(max_per_chat=0)
    bot = FakeBot()
    message = _update(1).message
    assert message is not None
    query = CallbackQuery(
        id="q1", from_user=DANA, chat_instance="c", message=message, data="name:yes:1"
    )
    query.set_bot(bot)  # type: ignore[arg-type]

    # Act
    await processor.process_update(Update(update_id=99, callback_query=query), anyio.sleep(0))

    # Assert
    assert (bot.answered, bot.sent) == ([EN.busy], [])


async def test_the_counts_go_back_down_and_idle_chats_cost_nothing() -> None:
    # Arrange
    processor = ChatOrderedProcessor()

    # Act
    for _ in range(3):
        await processor.process_update(_update(1), anyio.sleep(0))

    # Assert - nothing left behind for chat 1
    assert (processor._in_chat, len(processor._chat_locks)) == ({}, 0)  # noqa: SLF001


async def test_an_update_without_a_chat_just_runs() -> None:
    # Arrange
    processor = ChatOrderedProcessor()
    ran: list[str] = []

    async def handler() -> None:
        ran.append("ran")

    # Act
    await processor.process_update(Update(update_id=1), handler())

    # Assert
    assert ran == ["ran"]


async def test_initialize_and_shutdown_do_nothing() -> None:
    async with ChatOrderedProcessor():
        pass
