"""Who may talk to the agent, and with which eventer token.

`Conversation` only asks `token_for(user_id)`: the person's eventer-mcp token, or None if
they have no account here yet. B1's single owner and B2's real accounts (a database row
per Telegram user, token encrypted) are two answers to the same question, so swapping
one for the other doesn't touch the conversation code.
"""

from dataclasses import dataclass, field
from typing import Protocol


class Accounts(Protocol):
    async def token_for(self, user_id: int) -> str | None:
        """The eventer token of this Telegram user, or None if they have no account."""
        ...


@dataclass(frozen=True)
class SingleOwner:
    """B1: one Telegram user (OWNER_TELEGRAM_ID) acts with one eventer token
    (EVENTER_TOKEN). Everyone else has no account. Replaced by real accounts in B2."""

    token: str = field(repr=False)  # a secret: never in logs or tracebacks
    owner_id: int | None

    async def token_for(self, user_id: int) -> str | None:
        if self.owner_id is None or user_id != self.owner_id:
            return None
        return self.token
