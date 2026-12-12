"""Short-term memory of a chat, so "yes, do it" or "make it 3" make sense.

Each turn is kept as (the person's message exactly as Claude got it, the bot's final text):
- The person's message keeps its <context> note (prompts.user_turn): who wrote it and on
  which date. Group chats need "who said what", and repeating the message byte for byte
  keeps the prompt cache valid from one message to the next.
- Of the bot's side only the final text is kept, not the tool calls: the ids Claude needs
  can always be looked up again, and plain text keeps old turns small.

In memory for now (lost on restart); B2 moves it into the database in this same format.
"""

from collections import deque

from anthropic.types import MessageParam

MAX_TURNS = 10  # one turn = the person's message + the bot's answer


class ChatHistory:
    def __init__(self, max_turns: int = MAX_TURNS) -> None:
        self._max_turns = max_turns
        self._chats: dict[int, deque[tuple[MessageParam, str]]] = {}

    def messages(self, chat_id: int) -> list[MessageParam]:
        """The remembered turns, oldest first, as Claude messages."""
        result: list[MessageParam] = []
        for user_turn, bot_text in self._chats.get(chat_id, ()):
            result.append(user_turn)
            result.append({"role": "assistant", "content": bot_text})
        return result

    def add(self, chat_id: int, user_turn: MessageParam, bot_text: str) -> None:
        turns = self._chats.setdefault(chat_id, deque(maxlen=self._max_turns))
        turns.append((user_turn, bot_text))

    def forget(self, chat_id: int) -> None:
        self._chats.pop(chat_id, None)
