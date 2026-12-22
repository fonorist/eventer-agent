"""The agent loop: ask Claude, run the tools it asks for, give it the results, repeat.

One call to `Agent.answer` = one incoming message. It opens one MCP connection acting as
the sender, then loops until Claude answers in text:

    Claude --tool_use--> gateway.call(...) --tool_result--> Claude --text--> reply

The LAST allowed call is made with tool_choice "none": Claude can't ask for more tools,
so it has to tell the person what it did and what's left. (Running tools on the last
step and then giving up would change things without anyone hearing about it.)

Tool errors (not a member, item already claimed...) go back to Claude as errors with the
server's fix-it message, so it can explain or try another way. Errors that stop the whole
answer (network, API, time limit) are raised to the caller - which can still see in
`progress` what was already changed, so it never says a bare "try again" after the party
was created (asking again would create it twice).
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, cast

from anthropic.types import (
    Message,
    MessageParam,
    TextBlockParam,
    ToolParam,
    ToolResultBlockParam,
    Usage,
)
from mcp.types import Tool

from eventer_agent.agent.names import names_for
from eventer_agent.agent.policy import confirm_names
from eventer_agent.agent.prompts import system_prompt
from eventer_agent.agent.tools import to_claude_tools
from eventer_agent.gateway.mcp_client import McpGateway, McpSession, ToolOutcome

MAX_STEPS = 8  # Claude calls per message; a normal request needs 2-4
MAX_TOKENS = 1024  # per Claude call; answers are a few chat lines

# Prompt caching. A request is cached as a prefix: tools, then system, then messages.
# - The breakpoint at the end of the system prompt (`Agent._system`) caches tools + system,
#   which are the same for everyone: one entry serves every person and every chat. (A
#   cache entry only exists where a breakpoint wrote one; without this one, each person's
#   first message would pay for the whole tool list again.)
# - The top-level `cache_control` (automatic caching) puts a second breakpoint at the end
#   of the messages, so the next step of the same answer reuses the conversation so far.

Stop = Literal["done", "max_steps", "max_tokens", "refusal", "other"]


class MessagesApi(Protocol):
    """The part of the Anthropic client the loop uses (tests pass a scripted fake)."""

    async def create(self, **kwargs: Any) -> Message: ...


# What Claude gets instead of a confirm-first tool's result (agent/policy.py).
MAX_BATCH = 5  # confirm-first calls under one button
AWAITING_TAP = (
    "Not done yet: waits for the person's tap on ONE Confirm button (it covers every such "
    "action of this step). The bot shows the exact details under your answer - don't "
    'repeat them. Write one short line, e.g. "Add both? Tap Confirm." Never say it\'s done.'
)
TOO_MANY = (
    f"Not done: at most {MAX_BATCH} actions fit under one Confirm button. Tell the person "
    "in one short line to send the rest AFTER tapping Confirm (a new request before the "
    "tap replaces this button)."
)


@dataclass(frozen=True)
class ProposedCall:
    tool: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class Proposal:
    """The confirm-first tool calls Claude asked for in one step, NOT run: they wait for
    the person's tap on one button (front.py stores them; the tap runs exactly these
    calls, in order, with the person's token)."""

    calls: tuple[ProposedCall, ...]
    # id -> name for the ids in the calls that could be found (agent/names.py), for the
    # bot's own lines under the button.
    names: Mapping[str, str] = field(default_factory=dict)

    @property
    def tools(self) -> list[str]:
        return [call.tool for call in self.calls]


@dataclass
class Progress:
    """What one answer has done so far. The caller creates it and keeps it, so it's
    still readable when the answer fails or is cancelled half-way."""

    tool_calls: list[str] = field(default_factory=list)  # every call, in order
    changes: list[str] = field(default_factory=list)  # successful calls that change data
    # A changing call that was sent but hasn't answered yet. If the answer breaks off here
    # (time limit, dropped connection, read timeout), the server may well have saved it:
    # the person must hear "I may have done this", never a bare "try again".
    in_flight: str | None = None
    # One per Claude call, also when the answer then fails: what it cost (the log line,
    # usage.py). The only place the tokens are kept.
    usage: list[Usage] = field(default_factory=list)
    # The actions waiting for one tap, if the answer proposed any (one step's calls).
    # Only to be offered if the answer itself succeeded: the conversation clears it on
    # failure (no button without the words saying what it does).
    proposal: Proposal | None = None
    # Invite codes eventer-mcp made in this answer (create_invite): the 📤 Share button is
    # built from these, never from Claude's words alone (front.py)
    invite_codes: list[str] = field(default_factory=list)


@dataclass
class AgentReply:
    text: str  # "" if Claude gave no text (the caller says so in the person's language)
    stop: Stop  # "done", or why it stopped early


INVITE_TOOL = "create_invite"


def _invite_code(result: str) -> str | None:
    """The code in create_invite's result (its JSON `code`), or None if it isn't there."""
    try:
        code = json.loads(result).get("code")
    except (ValueError, AttributeError):
        return None
    return code if isinstance(code, str) and code else None


def _text_of(message: Message) -> str:
    return "\n".join(block.text for block in message.content if block.type == "text").strip()


def _stop_of(message: Message) -> Stop:
    match message.stop_reason:
        case "end_turn" | "stop_sequence" | "tool_use":
            return "done"
        case "max_tokens" | "refusal":
            return message.stop_reason
        case _:
            return "other"


def read_only_names(tools: Sequence[Tool]) -> frozenset[str]:
    """Tools the server marks read-only. Every other tool may change data: unknown =
    assume it changes something (the safe side for "tell the person what was done")."""
    return frozenset(
        tool.name for tool in tools if tool.annotations and tool.annotations.read_only_hint
    )


class LocalTools(Protocol):
    """Tools that run in the bot itself, next to eventer-mcp's (S1: music/tools.py).
    Listed AFTER the server's (a stable order keeps the prompt cache), never
    Confirm-first; `call` gets the sender's MCP session and never raises."""

    @property
    def definitions(self) -> Sequence[ToolParam]: ...

    @property
    def names(self) -> frozenset[str]: ...

    @property
    def read_only(self) -> frozenset[str]: ...

    async def call(
        self, name: str, arguments: dict[str, Any], mcp: McpSession, sender: int | None = None
    ) -> ToolOutcome: ...


class Agent:
    def __init__(
        self,
        api: MessagesApi,
        gateway: McpGateway,
        *,
        model: str,
        max_steps: int = MAX_STEPS,
        max_tokens: int = MAX_TOKENS,
        bot_username: str | None = None,
        local_tools: LocalTools | None = None,
    ) -> None:
        if max_steps < 1:
            raise ValueError("max_steps must be at least 1")
        self._api = api
        self._gateway = gateway
        self._model = model
        self._max_steps = max_steps
        self._max_tokens = max_tokens
        self._local = local_tools
        self._system: list[TextBlockParam] = [
            {
                "type": "text",
                "text": system_prompt(bot_username),
                "cache_control": {"type": "ephemeral"},
            }
        ]

    async def answer(
        self,
        *,
        token: str,
        history: list[MessageParam],
        turn: MessageParam,
        progress: Progress,
        sender: int | None = None,
    ) -> AgentReply:
        """Answer `turn` (the new message, built by prompts.user_turn) for the person who
        owns `token`. `progress` is filled in as tools run. `sender` (their Telegram id) goes
        to the bot's own tools only - never the token."""
        reply = AgentReply(text="", stop="done")
        async with self._gateway.connect(token) as mcp:
            server_tools = await mcp.tools()
            read_only = read_only_names(server_tools)
            confirm_first = confirm_names(server_tools)
            tools: list[ToolParam] = to_claude_tools(server_tools)
            local = self._local
            if local is not None:
                tools.extend(local.definitions)
                read_only |= local.read_only
            messages: list[MessageParam] = [*history, turn]

            for step in range(1, self._max_steps + 1):
                # After a proposal, Claude only words it: one last call without tools.
                last_step = step == self._max_steps or progress.proposal is not None
                # Changing tool_choice costs the cached messages on that one call (the
                # prompt cache keys on it): answers that reach the last step, and EVERY
                # proposal (its wording call) - see PLAN B4 part 2(d), cache lifetime.
                extra: dict[str, Any] = {"tool_choice": {"type": "none"}} if last_step else {}
                response = await self._api.create(
                    model=self._model,
                    max_tokens=self._max_tokens,
                    system=self._system,
                    tools=tools,
                    messages=messages,
                    # Automatic caching of the messages (see the note at the top).
                    cache_control={"type": "ephemeral"},
                    **extra,
                )
                progress.usage.append(response.usage)
                messages.append({"role": "assistant", "content": response.content})

                calls = [block for block in response.content if block.type == "tool_use"]
                if last_step or response.stop_reason != "tool_use" or not calls:
                    # On the last step tools are never run, even if Claude asked anyway.
                    reply.text = _text_of(response)
                    # step > 1 on the last step = every earlier call wanted tools, and this
                    # one was forced to sum up instead. (If Claude would have finished on its
                    # own right then, it's still labelled max_steps: telemetry only.)
                    if progress.proposal is not None:
                        reply.stop = _stop_of(response)
                    else:
                        reply.stop = "max_steps" if last_step and step > 1 else _stop_of(response)
                    return reply

                results: list[ToolResultBlockParam] = []
                proposed: list[ProposedCall] = []
                for call in calls:
                    if call.name in confirm_first:
                        results.append(_wait_for_tap(call.id, call.name, call.input, proposed))
                        continue
                    progress.tool_calls.append(call.name)
                    changing = call.name not in read_only
                    if changing:
                        progress.in_flight = call.name  # set BEFORE the call (see Progress)
                    # If this call breaks off, in_flight stays set: we can't tell whether the
                    # server saved it. (Even a failed connection can't be told apart here: the
                    # MCP client sends from its own task, so the call is cancelled and the
                    # real error only surfaces after the connection closes.)
                    arguments = cast(dict[str, Any], call.input)
                    if local is not None and call.name in local.names:
                        outcome = await local.call(call.name, arguments, mcp, sender)
                    else:
                        outcome = await mcp.call(call.name, arguments)
                    progress.in_flight = None  # answered: we know whether it happened
                    if changing and not outcome.is_error:
                        progress.changes.append(call.name)
                    if call.name == INVITE_TOOL and not outcome.is_error:
                        code = _invite_code(outcome.text)
                        if code is not None:
                            progress.invite_codes.append(code)
                    results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": call.id,
                            "content": outcome.text,
                            "is_error": outcome.is_error,
                        }
                    )
                if proposed:
                    # Names now, while the connection is open (read-only, best effort).
                    earlier = _result_texts(messages[len(history) + 1 :], results)
                    names = await names_for([c.arguments for c in proposed], earlier, mcp.call)
                    progress.proposal = Proposal(tuple(proposed), names)
                messages.append({"role": "user", "content": results})

        raise AssertionError("unreachable: the last step always returns")  # pragma: no cover


def _wait_for_tap(
    call_id: str, name: str, arguments: object, proposed: list[ProposedCall]
) -> ToolResultBlockParam:
    """A confirm-first call: not run. Up to MAX_BATCH of one step wait under one button."""
    if len(proposed) >= MAX_BATCH:
        return {
            "type": "tool_result",
            "tool_use_id": call_id,
            "content": TOO_MANY,
            "is_error": True,
        }
    proposed.append(ProposedCall(name, dict(cast(dict[str, Any], arguments))))
    return {"type": "tool_result", "tool_use_id": call_id, "content": AWAITING_TAP}


def _result_texts(
    messages: Sequence[MessageParam], pending: Sequence[ToolResultBlockParam]
) -> list[str]:
    """The text of every tool result in this answer so far (earlier steps + this step)."""
    blocks: list[Any] = list(pending)
    for message in messages:
        if message["role"] == "user" and isinstance(message["content"], list):
            blocks.extend(message["content"])
    return [
        block["content"]
        for block in blocks
        if isinstance(block, dict)
        and block.get("type") == "tool_result"
        and isinstance(block.get("content"), str)
    ]
