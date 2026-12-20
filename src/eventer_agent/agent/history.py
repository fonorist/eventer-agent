"""Short-term memory of a chat, so "yes, do it" or "make it 3" make sense.

Each turn is kept as (the person's message exactly as Claude got it, the bot's final text):
- The person's message keeps its <context> note (prompts.user_turn): who wrote it and on
  which date. Group chats need "who said what", and repeating the message byte for byte
  keeps the prompt cache valid from one message to the next.
- Of the bot's side only the final text is kept, not the tool calls: the ids Claude needs
  can always be looked up again, and plain text keeps old turns small.

`History` is what the conversation needs. `ChatHistory` keeps it in memory (tests);
the bot uses the database version (eventer_agent/history_store.py), same format.
"""

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from anthropic.types import MessageParam

MAX_TURNS = 10  # one turn = the person's message + the bot's answer


@dataclass(frozen=True)
class NewTurn:
    chat_id: int
    user_id: int
    user_turn: MessageParam
    bot_text: str


class History(Protocol):
    async def messages(self, chat_id: int) -> list[MessageParam]:
        """The remembered turns of a chat, oldest first, as Claude messages."""
        ...

    async def add(
        self, chat_id: int, user_id: int, user_turn: MessageParam, bot_text: str
    ) -> None: ...

    async def add_many(self, turns: Sequence[NewTurn]) -> None:
        """Several turns (in different chats) at once: all of them or none, where the store
        can do that (the database store writes them in one transaction)."""
        ...

    async def forget_chat(self, chat_id: int) -> None:
        """/reset: start this chat over."""
        ...

    async def forget_person(self, user_id: int) -> None:
        """/forget: every turn of this person, in every chat."""
        ...


class ChatHistory:
    def __init__(self, max_turns: int = MAX_TURNS) -> None:
        self._max_turns = max_turns
        self._chats: dict[int, deque[tuple[int, MessageParam, str]]] = {}

    async def messages(self, chat_id: int) -> list[MessageParam]:
        result: list[MessageParam] = []
        for _, user_turn, bot_text in self._chats.get(chat_id, ()):
            result.append(user_turn)
            result.append({"role": "assistant", "content": bot_text})
        return result

    async def add(self, chat_id: int, user_id: int, user_turn: MessageParam, bot_text: str) -> None:
        turns = self._chats.setdefault(chat_id, deque(maxlen=self._max_turns))
        turns.append((user_id, user_turn, bot_text))

    async def add_many(self, turns: Sequence[NewTurn]) -> None:
        for turn in turns:
            await self.add(turn.chat_id, turn.user_id, turn.user_turn, turn.bot_text)

    async def forget_chat(self, chat_id: int) -> None:
        self._chats.pop(chat_id, None)

    async def forget_person(self, user_id: int) -> None:
        for chat_id, turns in self._chats.items():
            self._chats[chat_id] = deque(
                (turn for turn in turns if turn[0] != user_id), maxlen=self._max_turns
            )
