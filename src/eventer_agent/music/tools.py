"""The music tools Claude gets next to eventer-mcp's (S1). They run here, not on the
server: `music_add` and `music_playlist`. Each first asks eventer-mcp for the event AS THE
SENDER (get_event): only a member gets an answer, and it gives the title the playlist is
named after. Then the desk talks to Spotify as the host.

Never Confirm-first (adding a song is harmless; George, 2026-12-22: "add at once").
"""

import json
import logging
from typing import Any, Protocol

from anthropic.types import ToolParam

from eventer_agent.agent.errors import where
from eventer_agent.gateway.mcp_client import ToolOutcome
from eventer_agent.music.desk import MusicDesk

log = logging.getLogger(__name__)

ADD = "music_add"
PLAYLIST = "music_playlist"
MAX_SONG = 500
TROUBLE = "Something went wrong with the playlist - try again in a minute."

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
        "name": PLAYLIST,
        "description": (
            "The event's shared Spotify playlist: its link and how many songs were added "
            "through the bot (made now if there's none yet)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"event_id": EVENT_ID},
            "required": ["event_id"],
        },
    },
]
NAMES = frozenset(definition["name"] for definition in DEFINITIONS)


class Caller(Protocol):
    async def call(self, name: str, arguments: dict[str, object]) -> ToolOutcome: ...


class MusicTools:
    """Local tools for the agent loop (agent/loop.py)."""

    def __init__(self, desk: MusicDesk) -> None:
        self._desk = desk
        self.definitions = DEFINITIONS
        self.names = NAMES

    async def call(self, name: str, arguments: dict[str, Any], mcp: Caller) -> ToolOutcome:
        """Never raises: a problem is an error result Claude can explain."""
        event_id = arguments.get("event_id")
        if not isinstance(event_id, str) or not event_id:
            return ToolOutcome("event_id is required.", True)
        try:
            event = await mcp.call("get_event", {"event_id": event_id})
            if event.is_error:  # not a member, no such event: the server's own words
                return event
            title = _title(event.text)
            if name == ADD:
                song = arguments.get("song")
                if not isinstance(song, str) or not song.strip():
                    return ToolOutcome("song is required.", True)
                result = await self._desk.add(
                    event_id=event_id, title=title, song_text=song[:MAX_SONG]
                )
            elif name == PLAYLIST:
                result = await self._desk.playlist(event_id=event_id, title=title)
            else:
                return ToolOutcome(f"Unknown tool {name}.", True)
        except Exception as error:
            log.error("music tool failed: error=%s at %s", type(error).__name__, where(error))
            return ToolOutcome(TROUBLE, True)
        return ToolOutcome(json.dumps(result, ensure_ascii=False), "error" in result)


def _title(event_text: str) -> str:
    try:
        body = json.loads(event_text)
    except ValueError:
        return "Party"
    event = body.get("event") if isinstance(body, dict) else None
    title = event.get("title") if isinstance(event, dict) else None
    return title if isinstance(title, str) and title.strip() else "Party"
