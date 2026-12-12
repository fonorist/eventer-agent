"""Short-term memory of a chat, so "yes, do it" or "make it 3" make sense.

B1 keeps it in memory (lost on restart) and stores only the text of each turn, not the
tool calls: the ids the model needs can always be looked up again with a tool, and
plain text keeps old turns small. B2 moves it into the database.
"""

from collections import deque

from anthropic.types import MessageParam

MAX_TURNS = 10  # one turn = the person's message + the bot's answer


class ChatHistory:
    def __init__(self, max_turns: int = MAX_TURNS) -> None:
        self._max_turns = max_turns
        self._chats: dict[int, deque[tuple[str, str]]] = {}

    def messages(self, chat_id: int) -> list[MessageParam]:
        """The remembered turns, oldest first, as Claude messages."""
        result: list[MessageParam] = []
        for user_text, bot_text in self._chats.get(chat_id, ()):
            result.append({"role": "user", "content": user_text})
            result.append({"role": "assistant", "content": bot_text})
        return result

    def add(self, chat_id: int, user_text: str, bot_text: str) -> None:
        turns = self._chats.setdefault(chat_id, deque(maxlen=self._max_turns))
        turns.append((user_text, bot_text))

    def forget(self, chat_id: int) -> None:
        self._chats.pop(chat_id, None)
