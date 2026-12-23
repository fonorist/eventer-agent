"""What the bot does with each Telegram update. Thin on purpose: read the update, call
one function of the front desk (front.py), draw the reply and its buttons.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from telegram import (
    Bot,
    BotCommandScopeChat,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    Update,
    User,
)
from telegram.constants import ChatAction, ChatType, ParseMode
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from eventer_agent.agent.texts import TEXTS, Texts, lang_of, menu_labels
from eventer_agent.bot.menus import menu_commands
from eventer_agent.bot.render import split_for_telegram
from eventer_agent.front import Front, Reply, Visitor

log = logging.getLogger(__name__)

FRONT = "front"  # key in application.bot_data
# Callback data of the inline buttons (bot/application.py routes all of them to `tapped`).
# "Yes" buttons carry a number: the name proposal they answer, or when /forget was asked -
# so an old button can't confirm something newer, and a /forget button expires.
FORGET_YES = "forget:yes"  # + ":<unix time asked>"
NAME_YES = "name:yes"  # + ":<proposal number>"
NAME_CHANGE = "name:change"
ACTION_YES = "act:yes"  # + ":<waiting action id>" (actions.py)
ACTION_NO = "act:no"  # + ":<waiting action id>"
INVITE_TAP = "inv:"  # + "<event id>": which event an /invite is for (front.py)
TAPS = (
    rf"^({FORGET_YES}:\d+|{NAME_YES}:\d+|{NAME_CHANGE}|{ACTION_YES}:\d+|{ACTION_NO}:\d+"
    rf"|{INVITE_TAP}[\w-]+)$"
)
HOST_MENUS = "host_menus"  # bot_data: chats whose ☰ Menu already has /newevent + /invite
TYPING_EVERY_SECONDS = 4.0  # Telegram shows "typing…" for about 5 seconds

Markup = InlineKeyboardMarkup | ReplyKeyboardMarkup | ReplyKeyboardRemove


def menu_keyboard(texts: Texts, *, music: bool) -> ReplyKeyboardMarkup:
    """The menu buttons under the input field. A tap sends the button's text as a message:
    all but "help" go to Claude like typed text (the prompt says what they ask for); "help"
    is answered here at once (LOCAL_BUTTONS); 💰 by the front desk itself (B4g). 🎵 only
    when the bot has the music tools. Adding things is typing - the grey placeholder in the
    empty input field shows how."""
    labels = menu_labels(texts, music=music)
    return ReplyKeyboardMarkup(
        [list(labels[:3]), list(labels[3:])],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder=texts.menu_placeholder,
    )


# The menu buttons answered without Claude: nothing is counted, no chat lock (nothing is
# read or changed). Matched by their exact text in every language, and answered in the
# BUTTON's language (the keyboard the person sees is in the language of their account's
# replies; /help instead goes by the app's language - there's no label to go by).
# The answer brings no keyboard: whoever has the menu keeps it (it's persistent), and
# someone without an account who types a label exactly doesn't get one.
LOCAL_BUTTONS: dict[str, str] = {texts.menu_help: texts.help for texts in TEXTS.values()}


def _front(context: ContextTypes.DEFAULT_TYPE) -> Front:
    return context.bot_data[FRONT]


def _visitor(message: Message, user: User, text: str | None = None) -> Visitor:
    return Visitor(
        chat_id=message.chat_id,
        user_id=user.id,
        telegram_name=user.first_name,
        lang=lang_of(user.language_code, text),
        app_lang=lang_of(user.language_code),
    )


def _markup(reply: Reply, texts: Texts) -> Markup | None:
    if reply.confirm_action is not None:
        yes, no = f"{ACTION_YES}:{reply.confirm_action}", f"{ACTION_NO}:{reply.confirm_action}"
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(texts.action_confirm, callback_data=yes),
                    InlineKeyboardButton(texts.action_cancel, callback_data=no),
                ]
            ]
        )
    if reply.keyboard:  # 🎉 New event's step: its answers + the grey example to type
        return ReplyKeyboardMarkup(
            [list(row) for row in reply.keyboard],
            resize_keyboard=True,
            is_persistent=True,
            input_field_placeholder=reply.hint,
        )
    if reply.choices:
        return InlineKeyboardMarkup(
            [
                [InlineKeyboardButton(label, callback_data=data) for label, data in row]
                for row in reply.choices
            ]
        )
    if reply.link_button is not None:
        label, url = reply.link_button
        return InlineKeyboardMarkup([[InlineKeyboardButton(label, url=url)]])
    if reply.confirm_forget is not None:
        data = f"{FORGET_YES}:{reply.confirm_forget}"
        return InlineKeyboardMarkup(
            [[InlineKeyboardButton(texts.forget_button, callback_data=data)]]
        )
    if reply.confirm_name is not None:
        yes = f"{NAME_YES}:{reply.confirm_name}"
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(texts.name_yes, callback_data=yes),
                    InlineKeyboardButton(texts.name_change, callback_data=NAME_CHANGE),
                ]
            ]
        )
    if reply.suggest_name:
        return ReplyKeyboardMarkup(
            [[KeyboardButton(reply.suggest_name)]], resize_keyboard=True, one_time_keyboard=True
        )
    if reply.menu:
        return menu_keyboard(texts, music=reply.music)
    if reply.remove_keyboard:
        return ReplyKeyboardRemove()
    return None


async def _send(
    message: Message,
    reply: Reply,
    visitor: Visitor,
    context: ContextTypes.DEFAULT_TYPE | None = None,
) -> None:
    """The reply, split for Telegram if long; buttons go on the last part. Then the
    notices to the other people involved, each to their own private chat; and for someone
    hosting, /newevent + /invite in their ☰ Menu (once per process)."""
    if not reply.text and not reply.notices:  # nothing to say (a double tap)
        return
    parts = split_for_telegram(reply.text)
    markup = _markup(reply, TEXTS[visitor.lang])
    for index, part in enumerate(parts):
        last = index == len(parts) - 1
        await message.reply_text(
            part,
            reply_markup=markup if last else None,
            parse_mode=ParseMode.HTML if reply.html else None,
        )
    for notice in reply.notices:
        try:
            await message.get_bot().send_message(chat_id=notice.telegram_user_id, text=notice.text)
        except TelegramError as error:  # e.g. they blocked the bot: never the reply's problem
            log.warning(
                "notice not sent: telegram_user=%s error=%s",
                notice.telegram_user_id,
                type(error).__name__,
            )
    if reply.host and context is not None:
        await _host_menu(message, visitor, context)


async def _host_menu(
    message: Message, visitor: Visitor, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """A host's own ☰ Menu with /newevent + /invite (B4g). The owner's is set at startup
    (it has /reset and /spotify too); a failure only costs the menu lines - typed, the
    commands work for everyone."""
    if visitor.user_id == _front(context).owner_id:
        return
    done: set[int] = context.bot_data.setdefault(HOST_MENUS, set())
    if visitor.chat_id in done:
        return
    try:
        await message.get_bot().set_my_commands(
            menu_commands(visitor.lang, host=True), scope=BotCommandScopeChat(visitor.chat_id)
        )
        done.add(visitor.chat_id)
    except TelegramError as error:
        log.warning("host menu not set: error=%s", type(error).__name__)


@asynccontextmanager
async def keep_typing(
    bot: Bot, chat_id: int, every: float = TYPING_EVERY_SECONDS
) -> AsyncIterator[None]:
    """Show "typing…" for as long as the block runs (an answer can take a minute)."""

    async def show() -> None:
        # A failed "typing…" must never break the answer itself.
        with suppress(TelegramError):
            await bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)

    async def repeat() -> None:
        while True:
            await asyncio.sleep(every)
            await show()

    await show()  # at once, not only after the first interval
    task = asyncio.create_task(repeat())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/start, or /start <invite code> from a link t.me/<bot>?start=<code>."""
    message, user = update.effective_message, update.effective_user
    if message is None or user is None:
        return
    payload = context.args[0] if context.args else None
    visitor = _visitor(message, user)
    async with keep_typing(context.bot, message.chat_id):
        reply = await _front(context).on_start(visitor, payload)
    await _send(message, reply, visitor, context)


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message, user = update.effective_message, update.effective_user
    if message is None:
        return
    # In a private chat the front desk decides: the menu buttons only for people with an
    # account (someone signing up would send a button's text as their name). Never in a
    # group: the buttons would show for everyone there.
    if message.chat.type == ChatType.PRIVATE and user is not None:
        visitor = _visitor(message, user)
        await _send(message, await _front(context).on_help(visitor), visitor, context)
        return
    lang = lang_of(user.language_code if user else None)
    await message.reply_text(TEXTS[lang].help)


async def not_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """A voice message, photo, sticker... in a private chat: say so instead of silence
    (a guest would think the bot is broken). Fixed text, no Claude, nothing counted. No
    front desk, so no chat lock: it reads and changes nothing. A photo's caption isn't
    read either (B7 decides what photos mean)."""
    message, user = update.effective_message, update.effective_user
    if message is None:
        return
    lang = lang_of(user.language_code if user else None)
    await message.reply_text(TEXTS[lang].text_only)


async def reset(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message, user = update.effective_message, update.effective_user
    if message is None:
        return
    await _front(context).reset(message.chat_id)
    lang = lang_of(user.language_code if user else None)
    await message.reply_text(TEXTS[lang].reset_done)


async def forget(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/forget: asks first with an inline button; the tap goes to forget_confirmed."""
    message, user = update.effective_message, update.effective_user
    if message is None or user is None:
        return
    visitor = _visitor(message, user)
    await _send(message, _front(context).on_forget(visitor), visitor)


async def new_event(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/newevent: 🎉 the steps, answered by the front desk itself (B4g)."""
    message, user = update.effective_message, update.effective_user
    if message is None or user is None:
        return
    visitor = _visitor(message, user)
    await _send(message, await _front(context).on_new_event(visitor), visitor, context)


async def whatsnew(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/whatsnew: the newest patch notes again (releases.py)."""
    message, user = update.effective_message, update.effective_user
    if message is None or user is None:
        return
    visitor = _visitor(message, user)
    await _send(message, await _front(context).on_whatsnew(visitor), visitor, context)


async def invite(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/invite: a fresh invite link with 📤 Share (B4g)."""
    message, user = update.effective_message, update.effective_user
    if message is None or user is None:
        return
    visitor = _visitor(message, user)
    async with keep_typing(context.bot, message.chat_id):
        reply = await _front(context).on_invite(visitor)
    await _send(message, reply, visitor, context)


async def spotify(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/spotify: the host connects his Spotify (S1). The front desk checks who asks."""
    message, user = update.effective_message, update.effective_user
    if message is None or user is None:
        return
    visitor = _visitor(message, user)
    pasted = " ".join(context.args) if context.args else None  # the local bot (see connect.py)
    await _send(message, await _front(context).on_spotify(visitor, pasted), visitor)


async def tapped(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """An inline button: "Yes, delete" (/forget) or "Yes" / "Change" (a typed name). Acts
    on whoever TAPPED (the update's user) - in a private chat that's the only person who
    could see the button. The buttons are taken away after a tap, so an old question
    can't be answered twice by accident."""
    query, user = update.callback_query, update.effective_user
    if query is None or user is None or not isinstance(query.message, Message):
        return
    # No query.answer() here: bot/updates.py acknowledges every tap a handler takes, as soon
    # as the tap has its place in line (a second answer would only cost a round-trip).
    visitor = _visitor(query.message, user)
    front = _front(context)
    data = query.data or ""
    if data.startswith(f"{FORGET_YES}:"):
        reply = await front.on_forget_confirmed(visitor, int(data.removeprefix(f"{FORGET_YES}:")))
    elif data.startswith(f"{NAME_YES}:"):
        # Creates the account and joins (and finds the host to tell): can take a while
        async with keep_typing(context.bot, query.message.chat_id):
            reply = await front.on_name_confirmed(visitor, int(data.removeprefix(f"{NAME_YES}:")))
    elif data == NAME_CHANGE:
        reply = await front.on_name_change(visitor)
    elif data.startswith(f"{ACTION_YES}:"):
        action_id = int(data.removeprefix(f"{ACTION_YES}:"))
        async with keep_typing(context.bot, query.message.chat_id):
            reply = await front.on_action(visitor, action_id, confirm=True)
    elif data.startswith(f"{ACTION_NO}:"):
        reply = await front.on_action(
            visitor, int(data.removeprefix(f"{ACTION_NO}:")), confirm=False
        )
    elif data.startswith(INVITE_TAP):  # B4g: makes the invite
        async with keep_typing(context.bot, query.message.chat_id):
            reply = await front.on_choice(visitor, data)
    else:  # not one of ours (application.py filters with TAPS, so this shouldn't happen)
        return
    with suppress(TelegramError):  # the question may be too old to edit: fine
        await query.edit_message_reply_markup(reply_markup=None)
    await _send(query.message, reply, visitor, context)


async def chat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """A text message in a private chat: a name while signing up, else the agent."""
    message, user = update.effective_message, update.effective_user
    if message is None or user is None or not message.text:
        return
    if (answer := LOCAL_BUTTONS.get(message.text.strip())) is not None:
        await message.reply_text(answer)
        return
    visitor = _visitor(message, user, message.text)
    async with keep_typing(context.bot, message.chat_id):
        reply = await _front(context).on_text(visitor, message.text)
    await _send(message, reply, visitor, context)


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Anything a handler didn't catch (e.g. Telegram refused to send). Logged by type
    only: the error's text could contain message content."""
    error = context.error
    update_id = update.update_id if isinstance(update, Update) else None
    log.error("handler failed: error=%s update_id=%s", type(error).__name__, update_id)
