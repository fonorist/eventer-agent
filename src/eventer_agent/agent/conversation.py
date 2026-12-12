"""One text message -> the reply. No Telegram here (bot/render.py fits the reply into
Telegram messages), so everything about a conversation can be tested without Telegram.

Who may talk, with which eventer token and under which name, is `Accounts`' question
(implemented outside agent/, in eventer_agent/accounts.py).
The bot's own messages (errors, "already done") are in the person's language
(agent/texts.py); Claude's answers are in whatever language they write.

Errors: the person gets a short message saying what happened. If something was already
changed before the failure, the message says so - "try again" alone would make them do it
twice. Logs get the error TYPE and where it happened, never its message: messages can
hold tool arguments or results (private).
"""

import logging
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Protocol

import anthropic
import anyio
import httpx2
from anthropic.types import MessageParam
from mcp import MCPError

from eventer_agent.agent.history import ChatHistory, History
from eventer_agent.agent.loop import Agent, AgentReply, Progress
from eventer_agent.agent.prompts import today_in_israel, user_turn
from eventer_agent.agent.texts import TEXTS, Lang, Texts, readable

log = logging.getLogger(__name__)

ANSWER_TIMEOUT_SECONDS = 180  # whole answer: up to 8 Claude calls + tools + a waking server

# Failures of eventer-mcp or the way to it (HTTP, MCP protocol, server asleep, and the
# MCP transport's own stream errors when a connection drops).
PLANNER_ERRORS: tuple[type[BaseException], ...] = (
    httpx2.HTTPError,
    MCPError,
    OSError,
    anyio.BrokenResourceError,
    anyio.ClosedResourceError,
    anyio.EndOfStream,
)
# Answers that may not say (fully) what was done: cut off, refused, other, or empty.
COMPLETE_STOPS = ("done", "max_steps")


@dataclass(frozen=True)
class Account:
    """What the conversation needs to know about a person who has an account."""

    token: str = field(repr=False)  # their eventer-mcp token: a secret
    # The name the others see in the event (set once at join). None = no stored name yet
    # (SingleOwner): the Telegram name is used instead.
    display_name: str | None = None


class Accounts(Protocol):
    async def account_for(self, user_id: int) -> Account | None:
        """This Telegram user's account, or None if they have none (yet)."""
        ...


@dataclass(frozen=True)
class Incoming:
    chat_id: int
    user_id: int
    name: str  # Telegram name; used only when the account has no display name
    text: str
    lang: Lang = "en"  # texts.lang_of: the message's script, else the Telegram app language


def where(error: BaseException) -> str:
    """file:line of the last frames in OUR code (library frames say little), without any
    values. Falls back to the last frames anywhere."""
    frames = traceback.extract_tb(error.__traceback__)
    ours = [frame for frame in frames if "eventer_agent" in Path(frame.filename).parts]
    shown = (ours or frames)[-3:]
    return " < ".join(f"{Path(frame.filename).name}:{frame.lineno}" for frame in reversed(shown))


def _progress_note(progress: Progress, lang: Lang) -> str | None:
    """What the person must know before asking again, or None if nothing changed."""
    texts = TEXTS[lang]
    notes = []
    if progress.changes:
        notes.append(texts.already_done.format(done=readable(progress.changes, lang)))
    if progress.in_flight:
        notes.append(texts.maybe_done.format(doing=readable([progress.in_flight], lang)))
    return "\n\n".join(notes) or None


def failure_message(error: Exception, texts: Texts) -> str:
    if isinstance(error, anthropic.APIError):
        return texts.ai_trouble
    if isinstance(error, TimeoutError):  # before OSError: TimeoutError is an OSError
        return texts.too_slow
    if isinstance(error, PLANNER_ERRORS):
        return texts.planner_trouble
    return texts.our_bug


class Conversation:
    def __init__(
        self,
        agent: Agent,
        accounts: Accounts,
        *,
        history: History | None = None,
        answer_timeout: float = ANSWER_TIMEOUT_SECONDS,
        today: Callable[[], date] = today_in_israel,
    ) -> None:
        self._agent = agent
        self._accounts = accounts
        self.history: History = history or ChatHistory()
        self._answer_timeout = answer_timeout
        self._today = today

    async def reply_to(self, incoming: Incoming) -> str:
        """The reply to send back (bot/render.py splits it for Telegram if needed)."""
        texts = TEXTS[incoming.lang]
        progress = Progress()
        turn: MessageParam | None = None  # the message as Claude gets it (kept in history)
        try:
            # The account lookup is inside the time limit and the error handling too: it
            # reads the database and decrypts, and the person must get an answer either way.
            with anyio.fail_after(self._answer_timeout):
                account = await self._accounts.account_for(incoming.user_id)
                if account is None:
                    return texts.not_open.format(user_id=incoming.user_id)
                turn = user_turn(
                    name=account.display_name or incoming.name,
                    today=self._today(),
                    chat="private",
                    text=incoming.text,
                )
                reply = await self._agent.answer(
                    token=account.token,
                    history=await self.history.messages(incoming.chat_id),
                    turn=turn,
                    progress=progress,
                )
        except Exception as error:
            return await self._failed(incoming, turn, progress, error)

        text = reply.text or texts.empty
        note = _progress_note(progress, incoming.lang)
        if note and (reply.stop not in COMPLETE_STOPS or not reply.text):
            # Cut off, refused or empty after a change: the answer may not say what was done.
            text = f"{text}\n\n{note}"
        await self.history.add(incoming.chat_id, incoming.user_id, turn, text)
        self._log_answer(reply, progress)
        return text

    async def _failed(
        self, incoming: Incoming, turn: MessageParam | None, progress: Progress, error: Exception
    ) -> str:
        # Only the type and the place: str(error) may contain tool arguments or results.
        log.error(
            "answer failed: error=%s at %s tools=%s changes=%s in_flight=%s",
            type(error).__name__,
            where(error),
            ",".join(progress.tool_calls) or "-",
            ",".join(progress.changes) or "-",
            progress.in_flight or "-",
        )
        message = failure_message(error, TEXTS[incoming.lang])
        note = _progress_note(progress, incoming.lang)
        if note is None or turn is None:
            return message  # nothing happened: safe to just try again; nothing to remember
        text = f"{message}\n\n{note}"
        # Remembered, so the next answer knows what already happened.
        await self.history.add(incoming.chat_id, incoming.user_id, turn, text)
        return text

    @staticmethod
    def _log_answer(reply: AgentReply, progress: Progress) -> None:
        # Never the message text in the log: only what was done and what it cost.
        log.info(
            "answered: stop=%s tools=%s claude_calls=%d input_tokens=%d cache_read=%d "
            "cache_write=%d output_tokens=%d",
            reply.stop,
            ",".join(progress.tool_calls) or "-",
            len(reply.usage),
            sum(u.input_tokens for u in reply.usage),
            sum(u.cache_read_input_tokens or 0 for u in reply.usage),
            sum(u.cache_creation_input_tokens or 0 for u in reply.usage),
            sum(u.output_tokens for u in reply.usage),
        )

    async def reset(self, chat_id: int) -> None:
        await self.history.forget_chat(chat_id)
