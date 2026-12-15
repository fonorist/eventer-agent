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


def EVERYTHING(update: object) -> bool:  # noqa: N802 - a constant-like predicate
    return True


class FakeBot:
    """What Message.reply_text / CallbackQuery.answer call, recorded. `answer_delay` makes
    acknowledging a tap take as long as a real network call."""

    def __init__(self, answer_delay: float = 0.0, answer_error: Exception | None = None) -> None:
        self.sent: list[str] = []
        self.answered: list[str] = []
        self.answer_delay = answer_delay
        self.answer_error = answer_error

    async def send_message(self, chat_id: int, text: str, **kwargs: Any) -> None:
        self.sent.append(text)

    async def answer_callback_query(
        self, callback_query_id: str, text: str | None = None, **kwargs: Any
    ) -> None:
        await anyio.sleep(self.answer_delay)
        if self.answer_error is not None:
            raise self.answer_error
        self.answered.append(text or "")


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
    processor = ChatOrderedProcessor(counts=EVERYTHING)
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
    processor = ChatOrderedProcessor(counts=EVERYTHING, max_answers=2)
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
    processor = ChatOrderedProcessor(counts=EVERYTHING)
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
    processor = ChatOrderedProcessor(counts=EVERYTHING, max_per_chat=0)
    bot = FakeBot()

    # Act
    await processor.process_update(_update(1, "привет", bot=bot), anyio.sleep(0))

    # Assert
    assert bot.sent == [RU.busy]


async def test_a_tap_over_the_limit_gets_one_moment_as_a_popup() -> None:
    # Arrange
    processor = ChatOrderedProcessor(counts=EVERYTHING, max_per_chat=0)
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
    processor = ChatOrderedProcessor(counts=EVERYTHING)

    # Act
    for _ in range(3):
        await processor.process_update(_update(1), anyio.sleep(0))

    # Assert - nothing left behind for chat 1
    assert (processor._in_chat, len(processor._chat_locks)) == ({}, 0)  # noqa: SLF001


async def test_an_update_without_a_chat_just_runs() -> None:
    # Arrange
    processor = ChatOrderedProcessor(counts=EVERYTHING)
    ran: list[str] = []

    async def handler() -> None:
        ran.append("ran")

    # Act
    await processor.process_update(Update(update_id=1), handler())

    # Assert
    assert ran == ["ran"]


async def test_initialize_and_shutdown_do_nothing() -> None:
    async with ChatOrderedProcessor(counts=EVERYTHING):
        pass


def _tap(chat_id: int, bot: FakeBot) -> Update:
    message = _update(chat_id, bot=bot).message
    assert message is not None
    query = CallbackQuery(
        id=f"q{next(_ids)}", from_user=DANA, chat_instance="c", message=message, data="name:yes:1"
    )
    query.set_bot(bot)  # type: ignore[arg-type]
    return Update(update_id=next(_ids), callback_query=query)


async def test_a_tap_is_acknowledged_before_it_waits_in_line() -> None:
    """Review finding: Telegram refuses answers to a press more than a few seconds old;
    a tap waiting behind a long answer used to die on its late answer()."""
    # Arrange - an answer is running in the chat
    processor = ChatOrderedProcessor(counts=EVERYTHING)
    gate = anyio.Event()
    bot = FakeBot()

    async def slow() -> None:
        await gate.wait()

    # Act
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(processor.process_update, _update(1, bot=bot), slow())
        await anyio.sleep(0.02)
        tasks.start_soon(processor.process_update, _tap(1, bot), anyio.sleep(0))
        await anyio.sleep(0.05)
        answered_while_waiting = list(bot.answered)
        gate.set()

    # Assert - acknowledged at once (empty answer = just stop the spinner)
    assert answered_while_waiting == [""]


async def test_updates_no_handler_acts_on_pass_straight_through() -> None:
    """An edited message is ignored on purpose: it must not take a place in line or get
    "one moment" - even when the chat's line is full."""
    # Arrange - a full line; nothing counts
    processor = ChatOrderedProcessor(counts=lambda update: False, max_per_chat=0)
    bot = FakeBot()
    ran: list[str] = []

    async def handler() -> None:
        ran.append("ran")

    # Act
    await processor.process_update(_update(1, bot=bot), handler())

    # Assert
    assert (ran, bot.sent) == (["ran"], [])


async def test_a_slow_tap_acknowledgement_doesnt_let_the_next_message_overtake() -> None:
    """Review finding (probe): "Change" tapped, then a name typed quickly - with the
    acknowledgement awaited before the tap took its place, the name ran first and the late
    "Change" then cleared it."""
    # Arrange - acknowledging takes 100 ms, like a real call to Telegram
    processor = ChatOrderedProcessor(counts=EVERYTHING)
    bot = FakeBot(answer_delay=0.1)
    ran: list[str] = []

    async def handler(name: str) -> None:
        ran.append(name)

    # Act - the tap arrives first, the typed name right after
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(processor.process_update, _tap(1, bot), handler("1: Change tap"))
        tasks.start_soon(processor.process_update, _update(1, "Dana", bot=bot), handler("2: name"))
    await _until(lambda: bot.answered)  # the acknowledgement runs on in the background

    # Assert - in arrival order, and the tap was still acknowledged
    assert (ran, bot.answered) == (["1: Change tap", "2: name"], [""])


async def test_the_cap_holds_while_a_tap_is_being_acknowledged() -> None:
    """The tap is counted before anything awaits, so a third update can't slip in."""
    # Arrange
    processor = ChatOrderedProcessor(counts=EVERYTHING)
    bot = FakeBot(answer_delay=0.1)
    ran: list[str] = []

    async def handler(name: str) -> None:
        ran.append(name)

    third = handler("3")

    # Act - tap, text and a third update, all at once
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(processor.process_update, _tap(1, bot), handler("1"))
        tasks.start_soon(processor.process_update, _update(1, bot=bot), handler("2"))
        tasks.start_soon(processor.process_update, _update(1, "again", bot=bot), third)

    # Assert - the third got "one moment" and never ran
    assert (ran, bot.sent) == (["1", "2"], [EN.busy])


async def test_an_acknowledgement_task_doesnt_linger() -> None:
    # Arrange
    processor = ChatOrderedProcessor(counts=EVERYTHING)

    # Act
    await processor.process_update(_tap(1, FakeBot()), anyio.sleep(0))
    await anyio.sleep(0.01)

    # Assert - the background task finished and was let go
    assert processor._acks == set()  # noqa: SLF001


async def test_shutdown_lets_the_last_acknowledgements_finish() -> None:
    # Arrange - a slow acknowledgement still running
    processor = ChatOrderedProcessor(counts=EVERYTHING)
    bot = FakeBot(answer_delay=0.1)
    await processor.process_update(_tap(1, bot), anyio.sleep(0))

    # Act
    await processor.shutdown()

    # Assert
    assert (bot.answered, processor._acks) == ([""], set())  # noqa: SLF001


async def test_an_unexpected_acknowledgement_error_is_logged_by_type_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Not a TelegramError (those are expected and ignored): logged like every other error -
    type and place, never its text, never a traceback."""
    # Arrange
    processor = ChatOrderedProcessor(counts=EVERYTHING)
    bot = FakeBot(answer_error=ValueError("secret detail"))

    # Act
    await processor.process_update(_tap(1, bot), anyio.sleep(0))
    await processor.shutdown()

    # Assert
    with check:
        assert "tap acknowledgement failed: error=ValueError at updates.py:" in caplog.text
    with check:
        assert "secret detail" not in caplog.text and "Traceback" not in caplog.text
