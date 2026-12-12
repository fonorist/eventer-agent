"""Who has an account here: Telegram user -> eventer token + display name.

The conversation asks `Accounts.account_for(user_id)` (the protocol lives next to it, in
agent/conversation.py). The answers live here, outside agent/, because the real one needs
the database, encryption and the eventer-mcp admin client - none of which the agent
should import.

B1/B2 start: `SingleOwner`. B2 adds the database version.
"""

from dataclasses import dataclass, field

from eventer_agent.agent.conversation import Account


@dataclass(frozen=True)
class SingleOwner:
    """One Telegram user (OWNER_TELEGRAM_ID) acts with one eventer token (EVENTER_TOKEN).
    Everyone else has no account. No stored display name: the Telegram name is used."""

    token: str = field(repr=False)  # a secret: never in logs or tracebacks
    owner_id: int | None

    async def account_for(self, user_id: int) -> Account | None:
        if self.owner_id is None or user_id != self.owner_id:
            return None
        return Account(token=self.token)
