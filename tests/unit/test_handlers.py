"""The Telegram handlers. Telegram and the front desk are faked - no network."""

import asyncio
import logging
import re
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from pytest_check import check
from telegram import (
    InlineKeyboardMarkup,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    Update,
)
from telegram.constants import ChatAction
from telegram.error import BadRequest, Forbidden, NetworkError
from telegram.ext import ContextTypes

from eventer_agent.agent.texts import EN, HE, MENU_LABELS, RU, menu_labels
from eventer_agent.bot import handlers
from eventer_agent.front import Reply, Visitor
from eventer_agent.notices import Notice

pytestmark = pytest.mark.anyio

DANA = Visitor(chat_id=10, user_id=7, telegram_name="Dana", lang="en", app_lang="en")


class FakeFront:
    def __init__(self, reply: Reply | None = None) -> None:
        self.reply = reply or Reply("ok")
        self.calls: list[tuple[str, Any]] = []

    async def on_start(self, visitor: Visitor, payload: str | None) -> Reply:
        self.calls.append(("start", (visitor, payload)))
        return self.reply

    async def on_text(self, visitor: Visitor, text: str) -> Reply:
        self.calls.append(("text", (visitor, text)))
        return self.reply

    def on_forget(self, visitor: Visitor) -> Reply:
        self.calls.append(("forget", visitor))
        return Reply(EN.forget_ask, confirm_forget=1797000000)

    async def on_forget_confirmed(self, visitor: Visitor, asked_at: int) -> Reply:
        self.calls.append(("forget_confirmed", (visitor, asked_at)))
        return Reply(EN.forgotten, remove_keyboard=True)

    async def on_spotify(self, visitor: Visitor, pasted: str | None) -> Reply:
        self.calls.append(("spotify", (visitor, pasted)))
        return self.reply

    async def on_help(self, visitor: Visitor) -> Reply:
        self.calls.append(("help", visitor))
        return self.reply

    async def on_name_confirmed(self, visitor: Visitor, proposal: int) -> Reply:
        self.calls.append(("name_confirmed", (visitor, proposal)))
        return Reply("Welcome!", remove_keyboard=True)

    async def on_name_change(self, visitor: Visitor) -> Reply:
        self.calls.append(("name_change", visitor))
        return Reply(EN.ask_name_short, suggest_name="Dana")

    async def reset(self, chat_id: int) -> None:
        self.calls.append(("reset", chat_id))

    async def on_action(self, visitor: Visitor, action_id: int, *, confirm: bool) -> Reply:
        self.calls.append(("action", (visitor, action_id, confirm)))
        return Reply(EN.action_done)

    async def on_choice(self, visitor: Visitor, data: str) -> Reply:
        self.calls.append(("choice", (visitor, data)))
        return self.reply

    async def on_new_event(self, visitor: Visitor) -> Reply:
        self.calls.append(("new_event", visitor))
        return self.reply

    async def on_invite(self, visitor: Visitor) -> Reply:
        self.calls.append(("invite", visitor))
        return self.reply

    async def on_whatsnew(self, visitor: Visitor) -> Reply:
        self.calls.append(("whatsnew", visitor))
        return self.reply

    owner_id: int | None = 1


def _message(text: str | None = "hi") -> Any:
    # spec=Message: isinstance() checks pass, like a real Telegram message
    message = AsyncMock(spec=Message)
    message.text = text
    message.chat_id = 10
    return message


def _update(
    text: str | None = "hi", language_code: str | None = None, *, user: bool = True
) -> tuple[Update, Any]:
    """A fake Update with just the fields the handlers read; returns it + its message."""
    message = _message(text)
    telegram_user = (
        SimpleNamespace(id=7, first_name="Dana", language_code=language_code) if user else None
    )
    fake: Any = SimpleNamespace(effective_message=message, effective_user=telegram_user)
    return cast(Update, fake), message


def _context(front: FakeFront, args: list[str] | None = None) -> tuple[Any, AsyncMock]:
    send_action = AsyncMock()
    fake: Any = SimpleNamespace(
        bot_data={handlers.FRONT: front},
        bot=SimpleNamespace(send_chat_action=send_action),
        args=args,
    )
    return cast(ContextTypes.DEFAULT_TYPE, fake), send_action


def _shown(markup: Any) -> Any:
    """What a keyboard shows (Telegram's markup objects can't be compared with ==)."""
    if isinstance(markup, ReplyKeyboardRemove):
        return "remove keyboard"
    if isinstance(markup, ReplyKeyboardMarkup):
        flags = (markup.resize_keyboard, markup.one_time_keyboard)
        return ("keyboard", [[button.text for button in row] for row in markup.keyboard], flags)
    if isinstance(markup, InlineKeyboardMarkup):
        rows = markup.inline_keyboard
        return ("inline", [[(button.text, button.callback_data) for button in row] for row in rows])
    return markup


def _sent(message: Any) -> list[tuple[str, Any]]:
    return [
        (c.args[0], _shown(c.kwargs["reply_markup"])) for c in message.reply_text.await_args_list
    ]


def _no_message_update() -> Update:
    fake: Any = SimpleNamespace(effective_message=None, effective_user=None, callback_query=None)
    return cast(Update, fake)


async def test_chat_passes_who_wrote_and_the_text_and_sends_the_reply() -> None:
    # Arrange - Russian text from a Telegram app set to Hebrew
    front = FakeFront(Reply("Sure, wine is yours."))
    context, send_action = _context(front)
    update, message = _update("я принесу вино", language_code="he")

    # Act
    await handlers.chat(update, context)

    # Assert - the language follows the message, not only the app
    with check:
        assert front.calls == [
            (
                "text",
                (
                    Visitor(chat_id=10, user_id=7, telegram_name="Dana", lang="ru", app_lang="he"),
                    "я принесу вино",
                ),
            )
        ]
    with check:
        assert _sent(message) == [("Sure, wine is yours.", None)]
    with check:
        send_action.assert_awaited_with(chat_id=10, action=ChatAction.TYPING)


async def test_start_passes_the_invite_code_from_the_link() -> None:
    # Arrange - t.me/<bot>?start=X7K2P9AB arrives as "/start X7K2P9AB"
    front = FakeFront()
    update, _ = _update("/start X7K2P9AB")

    # Act
    await handlers.start(update, _context(front, args=["X7K2P9AB"])[0])

    # Assert
    assert front.calls == [
        ("start", (Visitor(chat_id=10, user_id=7, telegram_name="Dana", lang="en"), "X7K2P9AB"))
    ]


async def test_start_without_a_code() -> None:
    # Arrange
    front = FakeFront()
    update, _ = _update("/start")

    # Act
    await handlers.start(update, _context(front, args=[])[0])

    # Assert
    assert front.calls[0][1][1] is None


async def test_a_suggested_name_becomes_a_one_tap_button() -> None:
    # Arrange
    update, message = _update("/start")

    # Act
    await handlers.start(update, _context(FakeFront(Reply(EN.ask_name, suggest_name="Dana")))[0])

    # Assert
    assert _sent(message) == [(EN.ask_name, ("keyboard", [["Dana"]], (True, True)))]


async def test_the_name_keyboard_is_removed_when_done() -> None:
    # Arrange
    update, message = _update("Dana")

    # Act
    await handlers.chat(update, _context(FakeFront(Reply("Welcome!", remove_keyboard=True)))[0])

    # Assert
    assert _sent(message) == [("Welcome!", "remove keyboard")]


async def test_a_long_reply_goes_out_in_several_messages_with_buttons_on_the_last() -> None:
    # Arrange
    update, message = _update()
    front = FakeFront(Reply("x" * 5000, remove_keyboard=True))

    # Act
    await handlers.chat(update, _context(front)[0])

    # Assert
    assert [(len(text), markup) for text, markup in _sent(message)] == [
        (4096, None),
        (904, "remove keyboard"),
    ]


async def test_chat_ignores_a_message_without_text() -> None:
    # Arrange
    front = FakeFront()
    update, message = _update(text=None)

    # Act
    await handlers.chat(update, _context(front)[0])

    # Assert
    assert (front.calls, message.reply_text.await_count) == ([], 0)


def _menu(texts: Any, music: bool = False) -> Any:
    second = [texts.menu_guests, texts.menu_music] if music else [texts.menu_guests]
    return (
        "keyboard",
        [[texts.menu_list, texts.menu_money, texts.menu_santa], [*second, texts.menu_help]],
        (True, None),
    )


async def test_help_in_a_private_chat_asks_the_front_desk_about_the_menu() -> None:
    # Arrange
    front = FakeFront(Reply(HE.help, menu=True))
    update, message = _update("/help", language_code="he")
    message.chat = SimpleNamespace(type="private")

    # Act
    await handlers.help_command(update, _context(front)[0])

    # Assert
    with check:
        assert [(kind, visitor.lang) for kind, visitor in front.calls] == [("help", "he")]
    with check:
        assert _sent(message) == [(HE.help, _menu(HE))]


async def test_help_in_a_group_is_the_plain_help_without_buttons() -> None:
    # Arrange
    front = FakeFront()
    update, message = _update("/help", language_code="he")
    message.chat = SimpleNamespace(type="group")

    # Act
    await handlers.help_command(update, _context(front)[0])

    # Assert
    with check:
        assert front.calls == []
    with check:
        message.reply_text.assert_awaited_once_with(HE.help)


async def test_the_menu_stays_under_the_input_field() -> None:
    # Arrange
    update, message = _update()

    # Act
    await handlers.chat(update, _context(FakeFront(Reply("Welcome!", menu=True)))[0])

    # Assert
    with check:
        assert _sent(message) == [("Welcome!", _menu(EN))]
    with check:
        assert message.reply_text.await_args.kwargs["reply_markup"].is_persistent is True


@pytest.mark.parametrize(
    ("label", "answer"),
    [
        (EN.menu_help, EN.help),
        (HE.menu_help, HE.help),
        (RU.menu_help, RU.help),
    ],
)
async def test_the_help_and_add_expense_buttons_answer_at_once_without_claude(
    label: str, answer: str
) -> None:
    # Arrange - the keyboard's language, not the app's
    front = FakeFront()
    update, message = _update(label, language_code="en")

    # Act
    await handlers.chat(update, _context(front)[0])

    # Assert
    with check:
        assert front.calls == []
    with check:  # no keyboard: a member keeps theirs, a stranger typing a label gets none
        message.reply_text.assert_awaited_once_with(answer)


@pytest.mark.parametrize("label", [EN.menu_list, HE.menu_money, RU.menu_santa, EN.menu_guests])
async def test_the_other_menu_buttons_go_to_claude_like_typed_text(label: str) -> None:
    # Arrange
    front = FakeFront()
    update, _ = _update(label)

    # Act
    await handlers.chat(update, _context(front)[0])

    # Assert
    assert [(kind, args[1]) for kind, args in front.calls] == [("text", label)]


def test_every_button_answered_here_is_a_menu_button() -> None:
    assert set(handlers.LOCAL_BUTTONS) <= MENU_LABELS


@pytest.mark.parametrize("texts", [EN, HE, RU], ids=["en", "he", "ru"])
def test_the_menu_labels_are_short_and_the_hint_fits(texts: Any) -> None:
    # A long label wraps on a phone and its emoji jumps onto a line of its own. Characters
    # are a rough proxy for width (wide letters, or an emoji of several code points like
    # 👨‍👩‍👧, count differently): check a new label on a phone.
    with check:
        assert all(len(label) <= 10 for label in menu_labels(texts))
    with check:  # Telegram's limit for the input field's placeholder
        assert 1 <= len(texts.menu_placeholder) <= 64


async def test_the_empty_input_field_shows_how_to_add_things() -> None:
    # Arrange
    update, message = _update()

    # Act
    await handlers.chat(update, _context(FakeFront(Reply("ok", menu=True)))[0])

    # Assert
    markup = message.reply_text.await_args.kwargs["reply_markup"]
    assert markup.input_field_placeholder == EN.menu_placeholder


def test_every_language_has_six_different_menu_buttons() -> None:
    labels = [label for texts in (EN, HE, RU) for label in menu_labels(texts)]
    # Different everywhere, so a tap is never read as another button
    assert len(labels) == 18 and len(set(labels)) == len(labels)


async def test_a_voice_message_gets_the_text_only_reply_without_the_front_desk() -> None:
    # Arrange - the handler only reads the message and the language
    front = FakeFront()
    update, message = _update("", language_code="ru")

    # Act
    await handlers.not_text(update, _context(front)[0])

    # Assert - a fixed text in their language; nothing reaches Claude or the counter
    message.reply_text.assert_awaited_once_with(RU.text_only)
    assert front.calls == []


async def test_reset_forgets_this_chat_in_the_persons_language() -> None:
    # Arrange
    front = FakeFront()
    update, message = _update("/reset", language_code="ru")

    # Act
    await handlers.reset(update, _context(front)[0])

    # Assert
    assert (front.calls, message.reply_text.await_args_list[0].args) == (
        [("reset", 10)],
        (RU.reset_done,),
    )


async def test_forget_asks_first_with_a_button() -> None:
    # Arrange
    update, message = _update("/forget")

    # Act
    await handlers.forget(update, _context(FakeFront())[0])

    # Assert
    assert _sent(message) == [
        (EN.forget_ask, ("inline", [[(EN.forget_button, f"{handlers.FORGET_YES}:1797000000")]]))
    ]


def _tap(data: str, *, edit_fails: bool = False) -> tuple[Any, Any, Any]:
    """A tap on an inline button: (update, the query, the message it was under)."""
    message = _message()
    query = SimpleNamespace(
        data=data,
        message=message,
        answer=AsyncMock(),
        edit_message_reply_markup=AsyncMock(
            side_effect=BadRequest("message is not modified") if edit_fails else None
        ),
    )
    user = SimpleNamespace(id=7, first_name="Dana", language_code=None)
    return SimpleNamespace(callback_query=query, effective_user=user), query, message


@pytest.mark.parametrize("edit_fails", [False, True], ids=["edited", "too_old_to_edit"])
async def test_the_yes_tap_forgets_whoever_tapped(edit_fails: bool) -> None:
    # Arrange
    front = FakeFront()
    update, query, message = _tap(f"{handlers.FORGET_YES}:1797000000", edit_fails=edit_fails)

    # Act
    await handlers.tapped(update, _context(front)[0])

    # Assert - the button is taken away, the deletion confirmed
    with check:
        assert front.calls == [("forget_confirmed", (DANA, 1797000000))]
    with check:
        query.edit_message_reply_markup.assert_awaited_once_with(reply_markup=None)
    with check:
        assert _sent(message) == [(EN.forgotten, "remove keyboard")]


@pytest.mark.parametrize(
    ("data", "call", "expected"),
    [
        (
            f"{handlers.NAME_YES}:3",
            ("name_confirmed", (DANA, 3)),
            [("Welcome!", "remove keyboard")],
        ),
        (
            handlers.NAME_CHANGE,
            ("name_change", DANA),
            [(EN.ask_name_short, ("keyboard", [["Dana"]], (True, True)))],
        ),
    ],
    ids=["yes", "change"],
)
async def test_the_name_taps_go_to_the_front_desk(
    data: str, call: Any, expected: list[Any]
) -> None:
    # Arrange
    front = FakeFront()
    update, _, message = _tap(data)

    # Act
    await handlers.tapped(update, _context(front)[0])

    # Assert
    assert (front.calls, _sent(message)) == ([call], expected)


async def test_the_name_yes_shows_typing_while_the_account_is_made() -> None:
    # Arrange - creating the account and joining can take seconds
    update, _, _ = _tap(f"{handlers.NAME_YES}:4")
    context, send_action = _context(FakeFront())

    # Act
    await handlers.tapped(update, context)

    # Assert
    send_action.assert_awaited_with(chat_id=10, action=ChatAction.TYPING)


async def test_a_typed_name_gets_yes_and_change_buttons() -> None:
    # Arrange
    update, message = _update("Dana K")
    front = FakeFront(Reply(EN.confirm_name.format(name="Dana K"), confirm_name=3))

    # Act
    await handlers.chat(update, _context(front)[0])

    # Assert
    buttons = [[(EN.name_yes, f"{handlers.NAME_YES}:3"), (EN.name_change, handlers.NAME_CHANGE)]]
    assert _sent(message) == [(EN.confirm_name.format(name="Dana K"), ("inline", buttons))]


@pytest.mark.parametrize(
    "handler",
    [
        handlers.start,
        handlers.help_command,
        handlers.reset,
        handlers.forget,
        handlers.tapped,
        handlers.chat,
    ],
)
async def test_updates_without_a_message_are_ignored(handler: Any) -> None:
    # Act + Assert - no crash, nothing to answer
    await handler(_no_message_update(), _context(FakeFront())[0])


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


@pytest.mark.parametrize(
    ("data", "matches"),
    [
        ("forget:yes:1797000000", True),
        ("name:yes:3", True),
        ("name:change", True),
        ("forget:yes", False),  # an old button from before the numbers: ignored
        ("name:yes:", False),
        ("name:yes:3:4", False),
    ],
)
def test_only_known_buttons_reach_the_tap_handler(data: str, matches: bool) -> None:
    assert bool(re.match(handlers.TAPS, data)) is matches


async def test_a_tap_leaves_the_acknowledgement_to_the_update_processor() -> None:
    """bot/updates.py acknowledges every tap a handler takes; answering again here would
    only cost a round-trip (and be refused)."""
    # Arrange
    front = FakeFront()
    update, query, message = _tap(f"{handlers.NAME_YES}:3")

    # Act
    await handlers.tapped(update, _context(front)[0])

    # Assert - the front desk ran, the reply went out, no second answer
    assert (front.calls, _sent(message), query.answer.await_count) == (
        [("name_confirmed", (DANA, 3))],
        [("Welcome!", "remove keyboard")],
        0,
    )


async def test_a_proposed_action_comes_with_confirm_and_cancel() -> None:
    # Arrange
    front = FakeFront(Reply("I'll add ₪120 for wine. Tap Confirm.", confirm_action=5))
    update, message = _update("I paid 120 for wine")

    # Act
    await handlers.chat(update, _context(front)[0])

    # Assert
    assert _sent(message) == [
        (
            "I'll add ₪120 for wine. Tap Confirm.",
            (
                "inline",
                [
                    [
                        (EN.action_confirm, f"{handlers.ACTION_YES}:5"),
                        (EN.action_cancel, f"{handlers.ACTION_NO}:5"),
                    ]
                ],
            ),
        )
    ]


@pytest.mark.parametrize(("data", "confirm"), [("act:yes:5", True), ("act:no:5", False)])
async def test_a_confirm_or_cancel_tap_goes_to_the_front_desk(data: str, confirm: bool) -> None:
    # Arrange
    front = FakeFront()
    update, query, _ = _tap(data)

    # Act
    await handlers.tapped(update, _context(front)[0])

    # Assert - the buttons are taken away; whoever tapped decides
    with check:
        assert front.calls == [("action", (DANA, 5, confirm))]
    with check:
        query.edit_message_reply_markup.assert_awaited_once_with(reply_markup=None)


def test_the_tap_pattern_takes_the_action_buttons() -> None:
    import re

    assert [
        bool(re.match(handlers.TAPS, d)) for d in ("act:yes:12", "act:no:3", "act:maybe:1")
    ] == [
        True,
        True,
        False,
    ]


async def test_notices_go_to_each_persons_private_chat_after_the_reply(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Arrange - two notices; Telegram refuses the first (they blocked the bot)
    front = FakeFront(Reply("Done ✅", notices=(Notice(21, "to A"), Notice(22, "to B"))))
    update, message = _update("hi")
    bot = message.get_bot.return_value
    bot.send_message = AsyncMock(side_effect=[Forbidden("blocked"), None])

    # Act
    await handlers.chat(update, _context(front)[0])

    # Assert - the reply first; the second notice still sent; the refusal only logged
    with check:
        assert _sent(message)[0][0] == "Done ✅"
    with check:
        assert [c.kwargs for c in bot.send_message.await_args_list] == [
            {"chat_id": 21, "text": "to A"},
            {"chat_id": 22, "text": "to B"},
        ]
    with check:
        assert "notice not sent: telegram_user=21 error=Forbidden" in caplog.text


@pytest.mark.parametrize(
    ("args", "pasted"),
    [
        (None, None),
        (
            ["http://127.0.0.1:8888/spotify/callback?code=c&state=s"],
            "http://127.0.0.1:8888/spotify/callback?code=c&state=s",
        ),
    ],
    ids=["link asked", "address pasted"],
)
async def test_spotify_passes_a_pasted_address_to_the_front_desk(
    args: list[str] | None, pasted: str | None
) -> None:
    # Arrange
    front = FakeFront(Reply("ok"))
    update, message = _update("/spotify")

    # Act
    await handlers.spotify(update, _context(front, args)[0])

    # Assert
    assert ([(kind, call[1]) for kind, call in front.calls], _sent(message)) == (
        [("spotify", pasted)],
        [("ok", None)],
    )


@pytest.mark.parametrize("music", [True, False], ids=["with music", "without"])
async def test_the_music_button_shows_only_when_the_bot_has_music(music: bool) -> None:
    # Arrange - review finding 2: without the tools, Claude would improvise an answer
    update, message = _update()

    # Act
    await handlers.chat(update, _context(FakeFront(Reply("ok", menu=True, music=music)))[0])

    # Assert
    assert _sent(message) == [("ok", _menu(EN, music))]


def test_every_label_stays_a_menu_label_even_without_music() -> None:
    # The name guard (front.py) refuses 🎵's text whether or not this bot shows it
    assert {EN.menu_music, HE.menu_music, RU.menu_music} <= MENU_LABELS


async def test_a_link_button_opens_its_address() -> None:
    # Arrange
    update, message = _update()
    reply = Reply("Tap it", link_button=("🎵 Connect Spotify", "https://accounts.spotify.com/x"))

    # Act
    await handlers.chat(update, _context(FakeFront(reply))[0])

    # Assert
    markup = message.reply_text.await_args.kwargs["reply_markup"]
    button = markup.inline_keyboard[0][0]
    assert (button.text, button.url) == ("🎵 Connect Spotify", "https://accounts.spotify.com/x")


async def test_quick_answers_are_inline_buttons_with_their_data() -> None:
    # Arrange
    update, message = _update()
    reply = Reply("When?", choices=((("Today", "ev:date:2026-12-12"),), (("✖️", "ev:date:x"),)))

    # Act
    await handlers.chat(update, _context(FakeFront(reply))[0])

    # Assert
    markup = message.reply_text.await_args.kwargs["reply_markup"]
    rows = [[(b.text, b.callback_data) for b in row] for row in markup.inline_keyboard]
    assert rows == [[("Today", "ev:date:2026-12-12")], [("✖️", "ev:date:x")]]


async def test_an_empty_reply_sends_nothing() -> None:
    # Arrange - a double tap on Confirm
    update, message = _update()

    # Act
    await handlers.chat(update, _context(FakeFront(Reply("")))[0])

    # Assert
    message.reply_text.assert_not_awaited()


async def test_a_steps_keyboard_shows_its_answers_and_the_example_to_type() -> None:
    # Arrange - 🎉 New event's date step
    update, message = _update()
    reply = Reply(EN.ev_ask_date, keyboard=((EN.ev_cancel,),), hint=EN.ev_hint_date)

    # Act
    await handlers.chat(update, _context(FakeFront(reply))[0])

    # Assert - under the input field, not inline; the grey example in the field
    markup = message.reply_text.await_args.kwargs["reply_markup"]
    assert (
        [[b.text for b in row] for row in markup.keyboard],
        markup.input_field_placeholder,
    ) == ([[EN.ev_cancel]], EN.ev_hint_date)


def test_the_invite_tap_matches_the_handlers_pattern() -> None:
    assert re.match(handlers.TAPS, "inv:evt_ab12cd34")


@pytest.mark.parametrize("data", ["inv:evt_ab12cd34"])
async def test_a_quick_answer_tap_goes_to_the_front_desk(data: str) -> None:
    # Arrange
    front = FakeFront()
    update, query, _ = _tap(data)

    # Act
    await handlers.tapped(update, _context(front)[0])

    # Assert - the buttons are taken away; whoever tapped answers
    with check:
        assert front.calls == [("choice", (DANA, data))]
    with check:
        query.edit_message_reply_markup.assert_awaited_once_with(reply_markup=None)


@pytest.mark.parametrize(
    ("command", "call"),
    [("new_event", "new_event"), ("invite", "invite"), ("whatsnew", "whatsnew")],
)
async def test_newevent_and_invite_go_to_the_front_desk(command: str, call: str) -> None:
    # Arrange
    front = FakeFront()
    update, message = _update("/x")

    # Act
    await getattr(handlers, command)(update, _context(front)[0])

    # Assert
    with check:
        assert [name for name, _ in front.calls] == [call]
    with check:
        message.reply_text.assert_awaited_once()


async def test_a_host_gets_newevent_and_invite_in_their_menu_once() -> None:
    # Arrange - Dana (7) isn't the owner; the reply says she hosts an event
    front = FakeFront(Reply("Created!", menu=True, host=True))
    context = _context(front)[0]
    update, message = _update()
    bot = SimpleNamespace(set_my_commands=AsyncMock(), send_message=AsyncMock())
    message.get_bot.return_value = bot

    # Act - twice
    await handlers.chat(update, context)
    await handlers.chat(update, context)

    # Assert - her own chat's menu, set once in this process
    bot.set_my_commands.assert_awaited_once()
    commands, scope = (
        bot.set_my_commands.await_args.args[0],
        bot.set_my_commands.await_args.kwargs["scope"],
    )
    assert ([c.command for c in commands], scope.chat_id) == (
        ["start", "help", "newevent", "invite", "whatsnew", "forget"],
        10,
    )


async def test_the_owners_menu_is_left_to_startup() -> None:
    # Arrange - the owner's menu (with /reset and /spotify) is set at startup
    front = FakeFront(Reply("Created!", menu=True, host=True))
    front.owner_id = 7
    update, message = _update()
    bot = SimpleNamespace(set_my_commands=AsyncMock())
    message.get_bot.return_value = bot

    # Act
    await handlers.chat(update, _context(front)[0])

    # Assert
    bot.set_my_commands.assert_not_awaited()


@pytest.mark.parametrize(("html", "mode"), [(True, "HTML"), (False, None)])
async def test_only_the_bots_html_texts_are_sent_as_html(html: bool, mode: str | None) -> None:
    # Arrange - the patch notes are HTML; everything else (Claude's words too) plain text
    update, message = _update()
    reply = Reply("<b>What's new</b>" if html else "a <b> from Claude stays text", html=html)

    # Act
    await handlers.chat(update, _context(FakeFront(reply))[0])

    # Assert
    assert message.reply_text.await_args.kwargs["parse_mode"] == mode
