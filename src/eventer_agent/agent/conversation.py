"""One text message from Telegram -> the reply to send back. No Telegram objects here,
so everything about a conversation can be tested without Telegram.

B1: one owner, one eventer token (from .env). B2 replaces both with real accounts: each
Telegram user gets their own eventer user and token.
"""

import logging
from dataclasses import dataclass

import anthropic

from eventer_agent.agent.history import ChatHistory
from eventer_agent.agent.loop import Agent

log = logging.getLogger(__name__)

TELEGRAM_LIMIT = 4096  # characters per message

NOT_OPEN = (
    "Hi! I'm not open to guests yet - I'm still being built. (Your Telegram id is {user_id}.)"
)
AI_TROUBLE = "Sorry, I can't think right now (the AI service had a problem). Try again in a minute."
PLANNER_TROUBLE = (
    "Sorry, I can't reach the event planner right now (it may be waking up). Try again in a minute."
)


@dataclass(frozen=True)
class Incoming:
    chat_id: int
    user_id: int
    name: str
    text: str


def split_for_telegram(text: str, limit: int = TELEGRAM_LIMIT) -> list[str]:
    """Telegram refuses messages over 4096 characters: cut at line breaks where possible."""
    parts: list[str] = []
    rest = text
    while len(rest) > limit:
        cut = rest.rfind("\n", 0, limit)
        if cut <= 0:
            cut = limit
        parts.append(rest[:cut])
        rest = rest[cut:].lstrip("\n")
    parts.append(rest)
    return parts


class Conversation:
    def __init__(
        self,
        agent: Agent,
        *,
        eventer_token: str,
        owner_telegram_id: int | None,
        history: ChatHistory | None = None,
    ) -> None:
        self._agent = agent
        self._eventer_token = eventer_token
        self._owner = owner_telegram_id
        self.history = history or ChatHistory()

    def may_chat(self, user_id: int) -> bool:
        return self._owner is not None and user_id == self._owner

    async def reply_to(self, incoming: Incoming) -> list[str]:
        """The messages to send back (usually one)."""
        if not self.may_chat(incoming.user_id):
            return [NOT_OPEN.format(user_id=incoming.user_id)]
        try:
            reply = await self._agent.answer(
                token=self._eventer_token,
                name=incoming.name,
                history=self.history.messages(incoming.chat_id),
                text=incoming.text,
            )
        except anthropic.APIError:
            # Out of credit, rate limit, overloaded... The message names no secret.
            log.exception("Claude API call failed")
            return [AI_TROUBLE]
        except Exception:
            # eventer-mcp asleep, unreachable or failing.
            log.exception("Answering failed")
            return [PLANNER_TROUBLE]

        self.history.add(incoming.chat_id, incoming.text, reply.text)
        # Never the message text in the log: only what was done and what it cost.
        log.info(
            "answered: stop=%s tools=%s claude_calls=%d input_tokens=%d cache_read=%d "
            "output_tokens=%d",
            reply.stop,
            ",".join(reply.tool_calls) or "-",
            len(reply.usage),
            sum(u.input_tokens for u in reply.usage),
            sum(u.cache_read_input_tokens or 0 for u in reply.usage),
            sum(u.output_tokens for u in reply.usage),
        )
        return split_for_telegram(reply.text)

    def reset(self, chat_id: int) -> None:
        self.history.forget(chat_id)
