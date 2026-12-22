"""The music tools Claude gets next to eventer-mcp's (S1). They run here, not on the
server: `music_add` and `music_playlist` (read only). Each first asks eventer-mcp:
- for the event AS THE SENDER (get_event): only a member gets an answer, and it gives the
  title the playlist is named after;
- for the same event AS THE HOST (the bot's owner, with his own token): music only for
  parties he's in. Otherwise any guest could create an event and fill the host's Spotify
  with public playlists named whatever they typed. (No name matching: the server answers.)
Then the desk talks to Spotify as the host.

B3 (groups): these tools must join the group allow-list like eventer-mcp's - until then
they're private-chat only, as the whole bot is.

Never Confirm-first (adding a song is harmless; George, 2026-12-22: "add at once").
"""

import json
import logging
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from typing import Any, Protocol

from anthropic.types import ToolParam

from eventer_agent.agent.errors import where
from eventer_agent.gateway.mcp_client import ToolOutcome
from eventer_agent.music.desk import MusicDesk

log = logging.getLogger(__name__)

ADD = "music_add"
PLAYLIST = "music_playlist"
REMOVE = "music_remove"
MAX_SONG = 500
TROUBLE = "Something went wrong with the playlist - try again in a minute."
NOT_HOSTS_PARTY = (
    "Music is only for the host's own parties (the host isn't in this event), so songs "
    "can't be added here."
)

EVENT_ID = {"type": "string", "description": "The event's id (from list_my_events)"}
DEFINITIONS: list[ToolParam] = [
    {
        "name": ADD,
        "description": (
            "Add a song to the event's shared Spotify playlist, at once (no Confirm). `song`: "
            "what the person asked for - a song name and/or artist, or a link to the song "
            "on Spotify, YouTube, Apple Music, Yandex Music, Deezer, SoundCloud or Shazam. "
            "One song per call. The playlist is made in the host's Spotify on the first "
            "song. Say exactly which track was added (title – artist) and give the link."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "event_id": EVENT_ID,
                "song": {"type": "string", "maxLength": MAX_SONG},
            },
            "required": ["event_id", "song"],
        },
    },
    {
        "name": REMOVE,
        "description": (
            "Take a song out of the event's shared playlist, at once. Only songs added "
            "through the bot: the person's own, or any if they're the event's host. `song`: "
            "its FULL title or artist, as the person named it; leave it out for the last "
            "song THIS person added (the host's too). If more than one fits, the result has "
            "`candidates`: ask which one, don't pick. Say which song was taken out."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "event_id": EVENT_ID,
                "song": {"type": "string", "maxLength": MAX_SONG},
            },
            "required": ["event_id"],
        },
    },
    {
        "name": PLAYLIST,
        "description": (
            "The event's shared Spotify playlist: its link and how many songs were added "
            "through the bot. Reads only: the playlist is made with the first song."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"event_id": EVENT_ID},
            "required": ["event_id"],
        },
    },
]
NAMES = frozenset(definition["name"] for definition in DEFINITIONS)
READ_ONLY = frozenset({PLAYLIST})
OwnerToken = Callable[[], Awaitable[str | None]]


class Caller(Protocol):
    async def call(self, name: str, arguments: dict[str, object]) -> ToolOutcome: ...


class Connector(Protocol):
    def connect(self, token: str) -> AbstractAsyncContextManager[Caller]: ...


class MusicTools:
    """Local tools for the agent loop (agent/loop.py)."""

    def __init__(self, desk: MusicDesk, gateway: Connector, owner_token: OwnerToken) -> None:
        self._desk = desk
        self._gateway = gateway
        self._owner_token = owner_token
        self.definitions = DEFINITIONS
        self.names = NAMES
        self.read_only = READ_ONLY

    async def _hosts_party(self, event_id: str) -> bool:
        """Is the bot's owner (the host) in this event? Asked as him: the server knows."""
        token = await self._owner_token()
        if token is None:
            return False
        async with self._gateway.connect(token) as owner:
            event = await owner.call("get_event", {"event_id": event_id})
        return not event.is_error

    async def call(
        self, name: str, arguments: dict[str, Any], mcp: Caller, sender: int | None = None
    ) -> ToolOutcome:
        """Never raises: a problem is an error result Claude can explain. `sender`: the
        asking guest's Telegram id - who added a song (stays the same after /forget and
        joining again, unlike a token)."""
        who = str(sender) if sender is not None else None
        event_id = arguments.get("event_id")
        if not isinstance(event_id, str) or not event_id:
            return ToolOutcome("event_id is required.", True)
        try:
            event = await mcp.call("get_event", {"event_id": event_id})
            if event.is_error:  # not a member, no such event: the server's own words
                return event
            if name not in NAMES:
                return ToolOutcome(f"Unknown tool {name}.", True)
            if not await self._hosts_party(event_id):
                return ToolOutcome(NOT_HOSTS_PARTY, True)
            title = _title(event.text)
            if name == ADD:
                song = arguments.get("song")
                if not isinstance(song, str) or not song.strip():
                    return ToolOutcome("song is required.", True)
                result = await self._desk.add(
                    event_id=event_id, title=title, song_text=song[:MAX_SONG], added_by=who
                )
            elif name == REMOVE:
                song = arguments.get("song")
                result = await self._desk.remove(
                    event_id=event_id,
                    song_text=song[:MAX_SONG] if isinstance(song, str) else "",
                    removed_by=who or "",
                    is_host=_is_host(event.text),
                )
            else:
                result = await self._desk.playlist(event_id=event_id)
        except Exception as error:
            log.error("music tool failed: error=%s at %s", type(error).__name__, where(error))
            return ToolOutcome(TROUBLE, True)
        return ToolOutcome(json.dumps(result, ensure_ascii=False), "error" in result)


def _is_host(event_text: str) -> bool:
    """The sender's role in get_event's answer (`event.my_role`)."""
    try:
        event = json.loads(event_text).get("event")
    except (ValueError, AttributeError):
        return False
    return isinstance(event, dict) and event.get("my_role") == "host"


def _title(event_text: str) -> str:
    try:
        body = json.loads(event_text)
    except ValueError:
        return "Party"
    event = body.get("event") if isinstance(body, dict) else None
    title = event.get("title") if isinstance(event, dict) else None
    return title if isinstance(title, str) and title.strip() else "Party"
