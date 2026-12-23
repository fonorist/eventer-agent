"""Which update goes to which handler (bot/application.py). No network: nothing is started."""

from types import SimpleNamespace
from typing import Any, cast

import pytest
from pytest_check import check
from telegram import (
    CallbackQuery,
    Chat,
    Message,
    MessageEntity,
    PhotoSize,
    Sticker,
    Update,
    User,
    Voice,
)
from telegram.error import NetworkError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    ChatMemberHandler,
    CommandHandler,
    MessageHandler,
    filters,
)

from eventer_agent.agent.texts import EN, HE, RU, TEXTS, Lang
from eventer_agent.bot import handlers
from eventer_agent.bot.application import (
    ALLOWED_UPDATES,
    PRIVATE_NOT_TEXT,
    PRIVATE_TEXT,
    acted_on,
    build_application,
    menu_commands,
    set_menu,
)
from eventer_agent.front import Front

FRONT = cast(Front, object())  # only stored, never used here
DANA = User(id=1, first_name="Dana", is_bot=False)


def _text_update(text: str, chat_type: str, *, edited: bool = False) -> Update:
    """Like Telegram sends it: a /command comes with a bot_command entity; an edit arrives
    as `edited_message` instead of `message`."""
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
    if edited:
        return Update(update_id=1, edited_message=message)
    return Update(update_id=1, message=message)


def test_handlers_and_the_front_desk_are_registered() -> None:
    # Act
    app = build_application("123456:test-token", FRONT)

    # Assert
    registered: list[Any] = app.handlers[0]
    commands = {
        command: h.callback
        for h in registered
        if isinstance(h, CommandHandler)
        for command in h.commands
    }
    texts = [h.callback for h in registered if isinstance(h, MessageHandler)]
    taps = [h.callback for h in registered if isinstance(h, CallbackQueryHandler)]
    assert commands == {
        "start": handlers.start,
        "help": handlers.help_command,
        "reset": handlers.reset,
        "forget": handlers.forget,
        "newevent": handlers.new_event,
        "invite": handlers.invite,
        "whatsnew": handlers.whatsnew,
        "spotify": handlers.spotify,
    }, "commands"
    assert (texts, taps, app.bot_data[handlers.FRONT], list(app.error_handlers)) == (
        [handlers.chat, handlers.not_text],
        [handlers.tapped],
        FRONT,
        [handlers.on_error],
    )


@pytest.mark.parametrize("command", ["start", "whatsnew", "forget"])
@pytest.mark.parametrize(
    ("chat_type", "expected"), [(Chat.PRIVATE, True), (Chat.GROUP, False)], ids=["private", "group"]
)
def test_signing_up_and_forgetting_only_happen_in_a_private_chat(
    command: str, chat_type: str, expected: bool
) -> None:
    # Arrange
    app = build_application("123456:test-token", FRONT)
    registered: list[Any] = app.handlers[0]
    [handler] = [h for h in registered if isinstance(h, CommandHandler) and command in h.commands]

    # Act
    matches = bool(handler.filters.check_update(_text_update(f"/{command}", chat_type)))

    # Assert
    assert matches is expected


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
def test_the_agent_only_answers_plain_text_in_private_chats(
    text: str, chat_type: str, expected: bool
) -> None:
    # Arrange
    update = _text_update(text, chat_type)

    # Act
    matches = bool(PRIVATE_TEXT.check_update(update))

    # Assert
    assert matches is expected


def test_an_edited_message_is_not_answered_again() -> None:
    """Telegram resends an edited message; answering it could repeat an action."""
    # Arrange
    update = _text_update("add 3 wines", Chat.PRIVATE, edited=True)

    # Act
    matches = bool(PRIVATE_TEXT.check_update(update))

    # Assert
    assert matches is False


class FakeBot:
    def __init__(self, *, fail: bool = False, fail_profile: bool = False) -> None:
        self.fail = fail
        self.fail_profile = fail_profile
        self.menus: list[tuple[str | None, list[str]]] = []
        self.chat_menus: list[tuple[int, str | None, list[str]]] = []
        self.profile: list[tuple[str | None, str, str]] = []

    async def set_my_commands(
        self, commands: Any, language_code: str | None = None, scope: Any = None
    ) -> None:
        if self.fail:
            raise NetworkError("down")
        names = [command.command for command in commands]
        if scope is None:
            self.menus.append((language_code, names))
        else:
            self.chat_menus.append((scope.chat_id, language_code, names))

    async def delete_my_commands(self, scope: Any = None, language_code: str | None = None) -> None:
        self.chat_menus.append((scope.chat_id, language_code, []))

    async def set_my_description(self, text: str, language_code: str | None = None) -> None:
        if self.fail_profile:
            raise NetworkError("down")
        self.profile.append((language_code, "description", text))

    async def set_my_short_description(self, text: str, language_code: str | None = None) -> None:
        self.profile.append((language_code, "about", text))


@pytest.mark.anyio
async def test_the_command_menu_is_set_in_each_language() -> None:
    # Arrange
    bot = FakeBot()

    # Act
    await set_menu(cast(Any, SimpleNamespace(bot=bot, bot_data={})))

    # Assert - English for every other language; guests get no /reset (George,
    # 2026-12-22); no host menu without a known host
    commands = ["start", "help", "whatsnew", "forget"]
    with check:
        assert bot.menus == [(None, commands), ("he", commands), ("ru", commands)]
    with check:
        assert bot.chat_menus == []


@pytest.mark.anyio
async def test_only_the_hosts_chat_lists_spotify() -> None:
    # Arrange - the bot has music, and the host is user 42
    bot = FakeBot()
    front = SimpleNamespace(owner_id=42, music=True)

    # Act
    await set_menu(cast(Any, SimpleNamespace(bot=bot, bot_data={handlers.FRONT: front})))

    # Assert
    host = ["start", "help", "newevent", "invite", "reset", "whatsnew", "forget", "spotify"]
    with check:
        assert all("spotify" not in names for _, names in bot.menus)
    with check:
        assert bot.chat_menus == [(42, None, host), (42, "he", host), (42, "ru", host)]


@pytest.mark.anyio
async def test_without_music_the_host_menu_has_no_spotify() -> None:
    # Arrange - review: Telegram keeps chat menus, so an old /spotify must be replaced
    bot = FakeBot()
    front = SimpleNamespace(owner_id=42, music=False)

    # Act
    await set_menu(cast(Any, SimpleNamespace(bot=bot, bot_data={handlers.FRONT: front})))

    # Assert - set again in every language, with /reset, without /spotify
    host = ["start", "help", "newevent", "invite", "reset", "whatsnew", "forget"]
    with check:
        assert bot.chat_menus == [(42, None, host), (42, "he", host), (42, "ru", host)]
    with check:
        assert len(bot.menus) == 3


@pytest.mark.anyio
async def test_the_bot_profile_is_set_in_each_language() -> None:
    # Arrange
    bot = FakeBot()

    # Act
    await set_menu(cast(Any, SimpleNamespace(bot=bot, bot_data={})))

    # Assert
    assert bot.profile == [
        (code, kind, getattr(texts, field))
        for code, texts in ((None, EN), ("he", HE), ("ru", RU))
        for kind, field in (("description", "description"), ("about", "about"))
    ]


@pytest.mark.anyio
async def test_a_failed_profile_keeps_the_menu_and_never_stops_the_bot(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Arrange
    bot = FakeBot(fail_profile=True)

    # Act
    await set_menu(cast(Any, SimpleNamespace(bot=bot, bot_data={})))

    # Assert
    with check:
        assert len(bot.menus) == 3
    with check:
        assert "bot profile not set: error=NetworkError" in caplog.text


@pytest.mark.parametrize("texts", [EN, HE, RU], ids=["en", "he", "ru"])
def test_the_profile_texts_fit_telegrams_limits(texts: Any) -> None:
    # Telegram refuses a longer description (512) or short description (120)
    with check:
        assert len(texts.description) <= 512
    with check:
        assert len(texts.about) <= 120


@pytest.mark.anyio
async def test_a_failed_menu_never_stops_the_bot(caplog: pytest.LogCaptureFixture) -> None:
    # Act + Assert - no exception, a warning
    await set_menu(cast(Any, SimpleNamespace(bot=FakeBot(fail=True), bot_data={})))
    assert "command menu not set: error=NetworkError" in caplog.text


def test_the_menu_texts_are_in_the_persons_language() -> None:
    assert [command.description for command in menu_commands("he", owner=True)] == [
        HE.cmd_start,
        HE.cmd_help,
        HE.cmd_new_event,
        HE.cmd_invite,
        HE.cmd_reset,
        HE.cmd_whatsnew,
        HE.cmd_forget,
    ]


def test_a_hosts_menu_has_newevent_and_invite_but_no_reset() -> None:
    names = [command.command for command in menu_commands("en", host=True)]

    assert names == ["start", "help", "newevent", "invite", "whatsnew", "forget"]


@pytest.mark.parametrize("lang", ["en", "he", "ru"])
def test_help_explains_every_button_and_command(lang: Lang) -> None:
    """George, 2026-12-22: /help "is not explaining enough" - it names every menu button
    and every command a person can send, in each language."""
    # Arrange
    texts = TEXTS[lang]
    buttons = [texts.menu_list, texts.menu_money, texts.menu_santa, texts.menu_guests]
    emojis = [label.split()[0] for label in [*buttons, texts.menu_music]]
    words = [*emojis, "/start", "/reset", "/forget", "/whatsnew", "/spotify", "📤"]

    # Act
    missing = [word for word in words if word not in texts.help]

    # Assert
    assert missing == []


def test_the_menu_is_set_when_the_bot_starts() -> None:
    assert build_application("123456:test-token", FRONT).post_init is set_menu


# Command handlers compare "/cmd@<bot>" with the bot's username, so messages need a bot.
BOT = SimpleNamespace(username="fonorist_eventer_bot")


def _with_bot(update: Update) -> Update:
    message = update.message or update.edited_message
    if message is not None:
        message.set_bot(BOT)  # type: ignore[arg-type]
    return update


def _tap_update(data: str) -> Update:
    message = _text_update("hi", Chat.PRIVATE).message
    assert message is not None
    query = CallbackQuery(id="q", from_user=DANA, chat_instance="c", message=message, data=data)
    return Update(update_id=2, callback_query=query)


@pytest.mark.parametrize(
    ("update", "expected"),
    [
        (_text_update("hello", Chat.PRIVATE), True),
        (_text_update("/forget", Chat.PRIVATE), True),
        (_text_update("hello", Chat.PRIVATE, edited=True), False),  # ignored on purpose
        (_text_update("hello", Chat.GROUP), False),  # no handler takes group text (yet)
        (_text_update("/help", Chat.GROUP), True),
        (_tap_update("name:yes:3"), True),
        (_tap_update("forget:yes"), False),  # an old button format: no handler takes it
        (Update(update_id=3), False),
        ("not an update", False),
    ],
    ids=[
        "message",
        "command",
        "edit",
        "group_text",
        "group_help",
        "our_tap",
        "old_tap",
        "empty",
        "other",
    ],
)
def test_an_update_counts_exactly_when_a_handler_takes_it(update: object, expected: bool) -> None:
    # Arrange
    app = build_application("123456:test-token", FRONT)
    if isinstance(update, Update):
        _with_bot(update)

    # Act + Assert
    assert acted_on(app, update) is expected


def _photo_update(chat_type: str) -> Update:
    receipt = Message(
        message_id=9,
        date=None,  # type: ignore[arg-type]  # not used by the filters
        chat=Chat(id=10, type=chat_type),
        from_user=DANA,
        photo=(PhotoSize(file_id="f", file_unique_id="u", width=800, height=600),),
    )
    return _with_bot(Update(update_id=5, message=receipt))


def test_a_new_handler_counts_by_itself() -> None:
    """Derived from the handlers, so B3's group photos (say) need no second list. (The
    old hand-made list counted only messages with text: a photo never counted.)"""
    # Arrange - a real photo in a GROUP: no handler takes it yet
    app = build_application("123456:test-token", FRONT)
    photo = _photo_update(Chat.GROUP)
    before = acted_on(app, photo)

    # Act
    app.add_handler(MessageHandler(filters.PHOTO & filters.ChatType.GROUPS, handlers.chat))

    # Assert - the same update, before and after
    assert (before, acted_on(app, photo)) == (False, True)


# What Telegram must be asked for so each handler class ever fires. A handler class missing
# here fails the test below: add its kind here AND to ALLOWED_UPDATES.
UPDATE_KIND = {
    CommandHandler: "message",
    MessageHandler: "message",
    CallbackQueryHandler: "callback_query",
    ChatMemberHandler: "my_chat_member",  # B3: the bot added to / removed from a group
}


def _not_asked_for(app: Application) -> list[str]:
    handlers_ = [h for group in app.handlers.values() for h in group]
    return [type(h).__name__ for h in handlers_ if UPDATE_KIND.get(type(h)) not in ALLOWED_UPDATES]


def test_telegram_is_asked_for_every_update_a_handler_takes() -> None:
    """ALLOWED_UPDATES goes to setWebhook and to polling: an update kind not in it never
    arrives - no error, the handler just never runs."""
    assert _not_asked_for(build_application("123456:test-token", FRONT)) == []


def test_a_handler_for_an_update_kind_not_asked_for_is_caught() -> None:
    # Arrange - what B3 would add for "the bot was added to a group"
    app = build_application("123456:test-token", FRONT)
    app.add_handler(ChatMemberHandler(handlers.chat))

    # Act + Assert
    assert _not_asked_for(app) == ["ChatMemberHandler"]


def _private_message(**content: Any) -> Update:
    message = Message(
        message_id=11,
        date=None,  # type: ignore[arg-type]  # not used by the filters
        chat=Chat(id=10, type=Chat.PRIVATE),
        from_user=DANA,
        **content,
    )
    return _with_bot(Update(update_id=7, message=message))


@pytest.mark.parametrize(
    ("update", "taken"),
    [
        (_private_message(voice=Voice(file_id="v", file_unique_id="v", duration=2)), True),
        (_photo_update(Chat.PRIVATE), True),
        (
            _private_message(
                sticker=Sticker(
                    file_id="s",
                    file_unique_id="s",
                    width=512,
                    height=512,
                    is_animated=False,
                    is_video=False,
                    type=Sticker.REGULAR,
                )
            ),
            True,
        ),
        (_text_update("hello", Chat.PRIVATE), False),  # text goes to Claude
        (_photo_update(Chat.GROUP), False),  # never answered in front of a group
        (_private_message(new_chat_title="x"), False),  # a service message, not a person
    ],
    ids=["voice", "photo", "sticker", "text", "group_photo", "service"],
)
def test_a_private_message_that_isnt_text_gets_the_text_only_reply(
    update: Update, taken: bool
) -> None:
    """A voice message got no answer at all (hosted check 2026-12-16)."""
    assert PRIVATE_NOT_TEXT.check_update(update) is taken
