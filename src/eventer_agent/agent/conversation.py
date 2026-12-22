"""One text message -> the reply. No Telegram here (bot/render.py fits the reply into
Telegram messages), so everything about a conversation can be tested without Telegram.

Who may talk is decided before this (front.py): the conversation gets the person's
`Account` (their eventer token and display name) with each message.
The bot's own messages (errors, "already done") are in the person's language
(agent/texts.py); Claude's answers are in whatever language they write.

Errors: the person gets a short message saying what happened. If something was already
changed before the failure, the message says so - "try again" alone would make them do it
twice. Logs get the error TYPE and where it happened, never its message: messages can
hold tool arguments or results (private).
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

import anyio
from anthropic.types import MessageParam

from eventer_agent.agent.errors import failure_message, where
from eventer_agent.agent.history import ChatHistory, History
from eventer_agent.agent.loop import Agent, AgentReply, Progress, Proposal
from eventer_agent.agent.prompts import today_in_israel, user_turn
from eventer_agent.agent.texts import TEXTS, Lang, readable

log = logging.getLogger(__name__)

ANSWER_TIMEOUT_SECONDS = 180  # whole answer: up to 8 Claude calls + tools + a waking server

# Answers that may not say (fully) what was done: cut off, refused, other, or empty.
COMPLETE_STOPS = ("done", "max_steps")


@dataclass(frozen=True)
class Account:
    """What the conversation needs to know about a person who has an account."""

    token: str = field(repr=False)  # their eventer-mcp token: a secret
    display_name: str  # the name the others see in the event (set once at sign-up)


@dataclass(frozen=True)
class Incoming:
    chat_id: int
    user_id: int
    text: str
    lang: Lang = "en"  # texts.lang_of: the message's script, else the Telegram app language
    # The bot's lines of the actions still waiting for this chat's Confirm (front.py).
    waiting: tuple[str, ...] = ()


def _progress_note(progress: Progress, lang: Lang) -> str | None:
    """What the person must know before asking again, or None if nothing changed."""
    texts = TEXTS[lang]
    notes = []
    if progress.changes:
        notes.append(texts.already_done.format(done=readable(progress.changes, lang)))
    if progress.in_flight:
        notes.append(texts.maybe_done.format(doing=readable([progress.in_flight], lang)))
    return "\n\n".join(notes) or None


class Conversation:
    def __init__(
        self,
        agent: Agent,
        *,
        history: History | None = None,
        answer_timeout: float = ANSWER_TIMEOUT_SECONDS,
        today: Callable[[], date] = today_in_israel,
    ) -> None:
        self._agent = agent
        self.history: History = history or ChatHistory()
        self._answer_timeout = answer_timeout
        self._today = today

    async def reply_to(
        self,
        incoming: Incoming,
        account: Account,
        *,
        progress: Progress | None = None,
        describe: Callable[[Proposal], str] | None = None,
    ) -> str:
        """The reply to send back (bot/render.py splits it for Telegram if needed). Pass a
        `progress` to read afterwards what the answer did and cost - also when it failed."""
        texts = TEXTS[incoming.lang]
        progress = progress if progress is not None else Progress()
        turn: MessageParam | None = None  # the message as Claude gets it (kept in history)
        try:
            with anyio.fail_after(self._answer_timeout):
                turn = user_turn(
                    name=account.display_name,
                    today=self._today(),
                    chat="private",
                    text=incoming.text,
                    waiting=incoming.waiting,
                )
                reply = await self._agent.answer(
                    token=account.token,
                    history=await self.history.messages(incoming.chat_id),
                    turn=turn,
                    progress=progress,
                    sender=incoming.user_id,
                )
        except Exception as error:
            return await self._failed(incoming, turn, progress, error)

        if reply.stop != "done" or not reply.text:
            # Cut off, refused or empty: the words saying what the button does may be
            # missing - no button.
            progress.proposal = None
        text = reply.text or texts.empty
        if progress.proposal is not None and describe is not None:
            # The bot's own lines under the button, IN the history too: Claude's words no
            # longer repeat the details, and the next answer must know what was proposed.
            text = f"{text}\n\n{describe(progress.proposal)}"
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
        progress.proposal = None  # no button without the words saying what it does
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
            len(progress.usage),
            sum(u.input_tokens for u in progress.usage),
            sum(u.cache_read_input_tokens or 0 for u in progress.usage),
            sum(u.cache_creation_input_tokens or 0 for u in progress.usage),
            sum(u.output_tokens for u in progress.usage),
        )

    async def reset(self, chat_id: int) -> None:
        await self.history.forget_chat(chat_id)
