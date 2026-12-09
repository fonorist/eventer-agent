"""The agent loop: ask Claude, run the tools it asks for, give it the results, repeat.

One call to `Agent.answer` = one incoming message. It opens one MCP connection acting as
the sender, then loops until Claude answers in text or the step limit is reached:

    Claude --tool_use--> gateway.call(...) --tool_result--> Claude --text--> reply

Tool errors (not a member, item already claimed...) go back to Claude as errors with the
server's fix-it message, so it can explain or try another way. Errors that stop the whole
answer (network, API) are raised to the caller, which tells the person.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Protocol, cast
from zoneinfo import ZoneInfo

from anthropic.types import Message, MessageParam, ToolParam, ToolResultBlockParam, Usage

from eventer_agent.agent.prompts import system_prompt
from eventer_agent.agent.tools import to_claude_tools
from eventer_agent.gateway.mcp_client import McpGateway

MAX_STEPS = 8  # Claude calls per message; a normal request needs 2-4
MAX_TOKENS = 1024  # per Claude call; answers are a few chat lines
TIMEZONE = ZoneInfo("Asia/Jerusalem")  # the party's time zone, not the server's (UTC)

GAVE_UP = (
    "Sorry, that took too many steps and I stopped. Could you ask again in a simpler way, "
    "one thing at a time?"
)
EMPTY = "Sorry, I have no answer for that. Could you say it differently?"


class MessagesApi(Protocol):
    """The part of the Anthropic client the loop uses (tests pass a scripted fake)."""

    async def create(self, **kwargs: Any) -> Message: ...


def today_in_israel() -> date:
    return datetime.now(TIMEZONE).date()


@dataclass
class AgentReply:
    text: str
    stop: str  # "done", or why it stopped early: "max_steps", "max_tokens", "refusal"...
    tool_calls: list[str] = field(default_factory=list)  # tool names, in call order
    usage: list[Usage] = field(default_factory=list)  # one per Claude call (cost in B4)


def _text_of(message: Message) -> str:
    return "\n".join(block.text for block in message.content if block.type == "text").strip()


class Agent:
    def __init__(
        self,
        api: MessagesApi,
        gateway: McpGateway,
        *,
        model: str,
        max_steps: int = MAX_STEPS,
        max_tokens: int = MAX_TOKENS,
        today: Callable[[], date] = today_in_israel,
    ) -> None:
        self._api = api
        self._gateway = gateway
        self._model = model
        self._max_steps = max_steps
        self._max_tokens = max_tokens
        self._today = today

    async def answer(
        self, *, token: str, name: str, history: list[MessageParam], text: str
    ) -> AgentReply:
        """Answer one message from the person who owns `token` (shown to Claude as `name`)."""
        reply = AgentReply(text="", stop="done")
        async with self._gateway.connect(token) as mcp:
            tools: list[ToolParam] = to_claude_tools(await mcp.tools())
            system = system_prompt(name=name, today=self._today())
            messages: list[MessageParam] = [*history, {"role": "user", "content": text}]

            for _ in range(self._max_steps):
                response = await self._api.create(
                    model=self._model,
                    max_tokens=self._max_tokens,
                    system=system,
                    tools=tools,
                    messages=messages,
                    # Automatic prompt caching: tools + system + earlier messages are
                    # reused from the previous call at a tenth of the input price.
                    cache_control={"type": "ephemeral"},
                )
                reply.usage.append(response.usage)
                messages.append({"role": "assistant", "content": response.content})

                calls = [block for block in response.content if block.type == "tool_use"]
                if response.stop_reason != "tool_use" or not calls:
                    reply.text = _text_of(response) or EMPTY
                    if response.stop_reason not in ("end_turn", "stop_sequence"):
                        reply.stop = str(response.stop_reason)
                    return reply

                results: list[ToolResultBlockParam] = []
                for call in calls:
                    reply.tool_calls.append(call.name)
                    outcome = await mcp.call(call.name, cast(dict[str, Any], call.input))
                    results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": call.id,
                            "content": outcome.text,
                            "is_error": outcome.is_error,
                        }
                    )
                messages.append({"role": "user", "content": results})

        reply.text, reply.stop = GAVE_UP, "max_steps"
        return reply
