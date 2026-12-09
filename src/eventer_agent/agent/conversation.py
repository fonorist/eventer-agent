"""One text message -> the reply. No Telegram here (bot/render.py fits the reply into
Telegram messages), so everything about a conversation can be tested without Telegram.

B1: one owner, one eventer token (from .env). B2 replaces both with real accounts: each
Telegram user gets their own eventer user and token.

Errors: the person gets a short message saying what happened. If something was already
changed before the failure, the message says so - "try again" alone would make them do it
twice. Logs get the error TYPE and where it happened, never its message: messages can
hold tool arguments or results (private).
"""

import logging
import traceback
from dataclasses import dataclass
from pathlib import Path

import anthropic
import anyio
import httpx2
from mcp import MCPError

from eventer_agent.agent.history import ChatHistory
from eventer_agent.agent.loop import EMPTY, Agent, AgentReply, Progress

log = logging.getLogger(__name__)

ANSWER_TIMEOUT_SECONDS = 180  # whole answer: up to 8 Claude calls + tools + a waking server

NOT_OPEN = (
    "Hi! I'm not open to guests yet - I'm still being built. (Your Telegram id is {user_id}.)"
)
AI_TROUBLE = "Sorry, I can't think right now (the AI service had a problem). Try again in a minute."
PLANNER_TROUBLE = (
    "Sorry, I can't reach the event planner right now (it may be waking up). Try again in a minute."
)
TOO_SLOW = "Sorry, that took too long and I stopped. Try again in a minute."
OUR_BUG = "Sorry, something went wrong on my side. Try again, or say it differently."
ALREADY_DONE = (
    "Before that, I had already done this: {done}. "
    "Please check before asking again, so nothing is done twice."
)
MAYBE_DONE = (
    "I was in the middle of this when it stopped, so it may have happened: {doing}. "
    "Please check before asking again."
)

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
class Incoming:
    chat_id: int
    user_id: int
    name: str
    text: str


def _readable(tool_names: list[str]) -> str:
    """create_event, add_item, add_item -> "create event, add item (2x)" """
    counts: dict[str, int] = {}
    for name in tool_names:
        counts[name] = counts.get(name, 0) + 1
    parts = [name.replace("_", " ") + (f" ({n}x)" if n > 1 else "") for name, n in counts.items()]
    return ", ".join(parts)


def _where(error: BaseException) -> str:
    """file:line of the last frames in OUR code (library frames say little), without any
    values. Falls back to the last frames anywhere."""
    frames = traceback.extract_tb(error.__traceback__)
    ours = [frame for frame in frames if "eventer_agent" in Path(frame.filename).parts]
    shown = (ours or frames)[-3:]
    return " < ".join(f"{Path(frame.filename).name}:{frame.lineno}" for frame in reversed(shown))


def _progress_note(progress: Progress) -> str | None:
    """What the person must know before asking again, or None if nothing changed."""
    notes = []
    if progress.changes:
        notes.append(ALREADY_DONE.format(done=_readable(progress.changes)))
    if progress.in_flight:
        notes.append(MAYBE_DONE.format(doing=_readable([progress.in_flight])))
    return "\n\n".join(notes) or None


def _failure_message(error: Exception) -> str:
    if isinstance(error, anthropic.APIError):
        return AI_TROUBLE
    if isinstance(error, TimeoutError):  # before OSError: TimeoutError is an OSError
        return TOO_SLOW
    if isinstance(error, PLANNER_ERRORS):
        return PLANNER_TROUBLE
    return OUR_BUG


class Conversation:
    def __init__(
        self,
        agent: Agent,
        *,
        eventer_token: str,
        owner_telegram_id: int | None,
        history: ChatHistory | None = None,
        answer_timeout: float = ANSWER_TIMEOUT_SECONDS,
    ) -> None:
        self._agent = agent
        self._eventer_token = eventer_token
        self._owner = owner_telegram_id
        self.history = history or ChatHistory()
        self._answer_timeout = answer_timeout

    def may_chat(self, user_id: int) -> bool:
        return self._owner is not None and user_id == self._owner

    async def reply_to(self, incoming: Incoming) -> str:
        """The reply to send back (bot/render.py splits it for Telegram if needed)."""
        if not self.may_chat(incoming.user_id):
            return NOT_OPEN.format(user_id=incoming.user_id)
        progress = Progress()
        try:
            with anyio.fail_after(self._answer_timeout):
                reply = await self._agent.answer(
                    token=self._eventer_token,
                    name=incoming.name,
                    history=self.history.messages(incoming.chat_id),
                    text=incoming.text,
                    progress=progress,
                )
        except Exception as error:
            return self._failed(incoming, progress, error)

        text = reply.text
        note = _progress_note(progress)
        if note and (reply.stop not in COMPLETE_STOPS or reply.text == EMPTY):
            # Cut off, refused or empty after a change: the answer may not say what was done.
            text = f"{text}\n\n{note}"
        self.history.add(incoming.chat_id, incoming.text, text)
        self._log_answer(reply, progress)
        return text

    def _failed(self, incoming: Incoming, progress: Progress, error: Exception) -> str:
        # Only the type and the place: str(error) may contain tool arguments or results.
        log.error(
            "answer failed: error=%s at %s tools=%s changes=%s in_flight=%s",
            type(error).__name__,
            _where(error),
            ",".join(progress.tool_calls) or "-",
            ",".join(progress.changes) or "-",
            progress.in_flight or "-",
        )
        message = _failure_message(error)
        note = _progress_note(progress)
        if note is None:
            return message  # nothing happened: safe to just try again; nothing to remember
        text = f"{message}\n\n{note}"
        # Remembered, so the next answer knows what already happened.
        self.history.add(incoming.chat_id, incoming.text, text)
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

    def reset(self, chat_id: int) -> None:
        self.history.forget(chat_id)
