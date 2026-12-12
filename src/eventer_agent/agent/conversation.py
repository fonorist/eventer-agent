"""One text message -> the reply. No Telegram here (bot/render.py fits the reply into
Telegram messages), so everything about a conversation can be tested without Telegram.

Who may talk, and with which eventer token, is `Accounts`' question (agent/accounts.py).
The bot's own messages (errors, "already done") are in the person's language
(agent/texts.py); Claude's answers are in whatever language they write.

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

from eventer_agent.agent.accounts import Accounts
from eventer_agent.agent.history import ChatHistory
from eventer_agent.agent.loop import Agent, AgentReply, Progress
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
class Incoming:
    chat_id: int
    user_id: int
    name: str
    text: str
    lang: Lang = "en"  # from the Telegram user's language_code (texts.lang_of)


def _where(error: BaseException) -> str:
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


def _failure_message(error: Exception, texts: Texts) -> str:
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
        history: ChatHistory | None = None,
        answer_timeout: float = ANSWER_TIMEOUT_SECONDS,
    ) -> None:
        self._agent = agent
        self.accounts = accounts
        self.history = history or ChatHistory()
        self._answer_timeout = answer_timeout

    async def reply_to(self, incoming: Incoming) -> str:
        """The reply to send back (bot/render.py splits it for Telegram if needed)."""
        texts = TEXTS[incoming.lang]
        token = await self.accounts.token_for(incoming.user_id)
        if token is None:
            return texts.not_open.format(user_id=incoming.user_id)
        progress = Progress()
        try:
            with anyio.fail_after(self._answer_timeout):
                reply = await self._agent.answer(
                    token=token,
                    name=incoming.name,
                    history=self.history.messages(incoming.chat_id),
                    text=incoming.text,
                    progress=progress,
                )
        except Exception as error:
            return self._failed(incoming, progress, error)

        text = reply.text or texts.empty
        note = _progress_note(progress, incoming.lang)
        if note and (reply.stop not in COMPLETE_STOPS or not reply.text):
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
        message = _failure_message(error, TEXTS[incoming.lang])
        note = _progress_note(progress, incoming.lang)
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
