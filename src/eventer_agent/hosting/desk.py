"""The host's own commands against eventer-mcp (B4g): which events someone hosts, a new
invite, 💰, and making the event a /newevent draft describes. Plain results; front.py turns
them into replies. Moved out of Front (review, like SpotifyConnect.offer for /spotify)."""

import json
import logging
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

import anyio

from eventer_agent.agent.errors import where
from eventer_agent.agent.texts import Lang
from eventer_agent.gateway.mcp_client import McpGateway
from eventer_agent.hosting.money import money_view

log = logging.getLogger(__name__)

MAX_EVENTS = 5  # events in one 💰 answer, and invite choices
CREATE_SECONDS = 30.0  # create_event's own limit, well under the answer's (front.py)


@dataclass(frozen=True)
class Invite:
    kind: Literal["none", "pick", "made", "refused"]
    events: tuple[dict[str, Any], ...] = ()  # "pick": the events they host
    title: str = ""  # "made"
    code: str = ""  # "made"
    reason: str = ""  # "refused": eventer-mcp's words


@dataclass(frozen=True)
class Created:
    """ "unknown": no answer after create_event was sent - the event MAY exist (the person
    must check, never "try again": that could make it twice)."""

    kind: Literal["made", "refused", "unknown"]
    title: str = ""
    reason: str = ""


class HostDesk:
    def __init__(self, gateway: McpGateway, *, create_seconds: float = CREATE_SECONDS) -> None:
        self._gateway = gateway
        self._create_seconds = create_seconds

    async def my_events(self, token: str, *, hosting: bool) -> list[dict[str, Any]]:
        async with self._gateway.connect(token) as mcp:
            outcome = await mcp.call("list_my_events", {})
        if outcome.is_error:
            raise RuntimeError("list_my_events refused")
        events = json.loads(outcome.text).get("events") or []
        return [e for e in events if not hosting or e.get("my_role") == "host"]

    async def invite(self, token: str, event_id: str | None) -> Invite:
        """A new invite for the one event they host (or `event_id` of theirs)."""
        hosted = await self.my_events(token, hosting=True)
        if event_id is not None:
            hosted = [e for e in hosted if e.get("id") == event_id]
        if not hosted:
            return Invite("none")
        if len(hosted) > 1:
            return Invite("pick", events=tuple(hosted[:MAX_EVENTS]))
        event = hosted[0]
        async with self._gateway.connect(token) as mcp:
            outcome = await mcp.call("create_invite", {"event_id": event["id"]})
        if outcome.is_error:
            return Invite("refused", reason=outcome.text)
        return Invite("made", title=event["title"], code=json.loads(outcome.text)["code"])

    async def money(self, token: str, lang: Lang, today: date) -> str | None:
        """💰 for every event they're in, coming ones first (then past ones, newest first),
        at most MAX_EVENTS. An event eventer-mcp refuses is left out, not the whole answer
        (review). None: they're in no event."""
        events = await self.my_events(token, hosting=False)
        if not events:
            return None
        coming = sorted((e for e in events if e["date"] >= today.isoformat()), key=_date)
        past = sorted((e for e in events if e["date"] < today.isoformat()), key=_date)
        blocks = []
        async with self._gateway.connect(token) as mcp:
            for event in [*coming, *reversed(past)][:MAX_EVENTS]:
                args = {"event_id": event["id"]}
                spent = await mcp.call("list_expenses", args)
                settle = await mcp.call("settle_up", args)
                if spent.is_error or settle.is_error:
                    log.warning("money: an event was refused - left out")
                    continue
                blocks.append(
                    money_view(
                        event["title"], json.loads(spent.text), json.loads(settle.text), lang
                    )
                )
        if not blocks:
            raise RuntimeError("every event's money was refused")
        return "\n\n".join(blocks)

    async def create(self, token: str, arguments: dict[str, object]) -> Created:
        """create_event with the person's own token. A refusal saved nothing; NO answer -
        a dropped connection, or a slow server past this call's OWN limit - may have saved
        it: "unknown". The own limit matters (review): the answer's time limit outside
        cancels with a BaseException that no `except Exception` sees, and its "took too
        long, try again" would invite a second event."""
        outcome = None
        with anyio.move_on_after(self._create_seconds):
            try:
                async with self._gateway.connect(token) as mcp:
                    outcome = await mcp.call("create_event", arguments)
            except Exception as error:
                log.error(
                    "create_event without an answer: error=%s at %s",
                    type(error).__name__,
                    where(error),
                )
                return Created("unknown")
        if outcome is None:
            log.error("create_event without an answer: its time limit")
            return Created("unknown")
        if outcome.is_error:
            return Created("refused", reason=outcome.text)
        return Created("made", title=json.loads(outcome.text)["event"]["title"])


def _date(event: dict[str, Any]) -> str:
    return str(event.get("date", ""))
