"""The party playlist (S1): one Spotify playlist per event, in the host's account, made
on the first song and named after the event. Songs are added at once (no Confirm: it's
harmless), and the same song isn't added twice to one event.

The host's refresh token is kept encrypted (SpotifyLink); the access token (1 hour) only
in memory. One lock: two guests asking for the first song at the same moment must not
make two playlists. Everything here talks to Spotify as the HOST - membership in the
event is checked before (music/tools.py asks eventer-mcp as the guest).
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import anyio
from sqlalchemy import Engine
from sqlmodel import Session, select

from eventer_agent.crypto import TokenBox
from eventer_agent.db import EventPlaylist, EventTrack, SpotifyLink, run_in_session, utcnow
from eventer_agent.music.links import FetchTitle, Problem, Song, read_song
from eventer_agent.music.spotify import Playlist, Spotify, SpotifyError, Track

log = logging.getLogger(__name__)

EARLY_REFRESH_SECONDS = 60.0
PLAYLIST_NAME = "{title} Playlist"
PLAYLIST_DESCRIPTION = "Songs for {title}, added by the guests through EventerBot."
MAX_TITLE = 80

# What Claude is told when something didn't work - plain words it can pass on
PROBLEMS: dict[Problem | str, str] = {
    "not_a_song": "That link isn't a song (an album, a playlist or an artist?). Ask for the "
    "song's name or a link to one song.",
    "unknown_site": "That link isn't from a music site I can read (Spotify, YouTube, Apple "
    "Music, Yandex Music, Deezer, SoundCloud, Shazam). Ask for the song's name.",
    "no_title": "I couldn't read which song that link is. Ask for the song's name.",
    "empty": "No song given. Ask which song to add.",
    "not_found": "Spotify found no song for that. Ask for the exact name and the artist.",
    "not_connected": "The host hasn't connected Spotify yet (the host sends /spotify once).",
    "spotify_down": "Spotify didn't answer - try again in a minute.",
}


@dataclass
class _Access:
    token: str
    expires_at: float


class MusicDesk:
    def __init__(
        self,
        engine: Engine,
        box: TokenBox,
        spotify: Spotify,
        fetch_title: FetchTitle,
        now: Callable[[], float] = time.time,
    ) -> None:
        self._engine = engine
        self._box = box
        self._spotify = spotify
        self._fetch_title = fetch_title
        self._now = now
        self._access: _Access | None = None
        self._lock = anyio.Lock()

    # --- the host's account ----------------------------------------------------------------

    async def connect(self, code: str, redirect_uri: str) -> None:
        """After /spotify: Spotify's code -> tokens; the refresh token is kept encrypted.
        Raises SpotifyError if Spotify refuses the code."""
        tokens = await self._spotify.exchange(code, redirect_uri)
        if tokens.refresh is None:
            raise SpotifyError("exchange", 0)
        await self._save_refresh(tokens.refresh)
        self._access = _Access(tokens.access, self._now() + tokens.expires_in)

    async def _save_refresh(self, refresh: str) -> None:
        locked = self._box.lock(refresh)

        def save(session: Session) -> None:
            session.merge(SpotifyLink(id=1, refresh_token_encrypted=locked, updated_at=utcnow()))

        await run_in_session(self._engine, save)

    async def _token(self) -> str | None:
        """A working access token, or None if the host never connected."""
        if self._access and self._access.expires_at - EARLY_REFRESH_SECONDS > self._now():
            return self._access.token
        link = await run_in_session(self._engine, lambda session: session.get(SpotifyLink, 1))
        if link is None:
            return None
        tokens = await self._spotify.refresh(self._box.unlock(link.refresh_token_encrypted))
        if tokens.refresh is not None:  # Spotify rotated it: the old one stops working
            await self._save_refresh(tokens.refresh)
        self._access = _Access(tokens.access, self._now() + tokens.expires_in)
        return tokens.access

    # --- what guests ask for ---------------------------------------------------------------

    async def add(self, *, event_id: str, title: str, song_text: str) -> dict[str, Any]:
        """Add a song to the event's playlist. A result for Claude (never raises for a
        Spotify problem: it says so in `error`)."""
        song = await read_song(song_text, self._fetch_title)
        if not isinstance(song, Song):
            return {"error": PROBLEMS[song]}
        try:
            async with self._lock:
                access = await self._token()
                if access is None:
                    return {"error": PROBLEMS["not_connected"]}
                track = await self._find(access, song)
                if track is None:
                    return {"error": PROBLEMS["not_found"], "searched_for": song.query}
                playlist = await self._playlist(access, event_id, title)
                if await self._has(event_id, track.id):
                    return {
                        "already_in_playlist": track.label,
                        "playlist_url": playlist.url,
                    }
                await self._spotify.add(access, playlist.id, track.uri)
                await self._remember(event_id, track.id)  # best effort: it IS added
        except SpotifyError as error:
            log.warning("spotify failed: where=%s status=%s", error.where, error.status)
            if error.status in (401, 403):
                self._access = None  # maybe revoked: the next call refreshes again
            return {"error": PROBLEMS["spotify_down"]}
        result: dict[str, Any] = {"added": track.label, "playlist_url": playlist.url}
        if song.query:
            result["searched_for"] = song.query  # so Claude can say what it looked for
        return result

    async def playlist(self, *, event_id: str, title: str) -> dict[str, Any]:
        """The event's playlist link (made now if there's none yet) and its song count."""
        try:
            async with self._lock:
                access = await self._token()
                if access is None:
                    return {"error": PROBLEMS["not_connected"]}
                playlist = await self._playlist(access, event_id, title)
        except SpotifyError as error:
            log.warning("spotify failed: where=%s status=%s", error.where, error.status)
            return {"error": PROBLEMS["spotify_down"]}
        return {"playlist_url": playlist.url, "songs_added": await self._count(event_id)}

    async def _find(self, access: str, song: Song) -> Track | None:
        if song.spotify_id is not None:
            return await self._spotify.track(access, song.spotify_id)
        return await self._spotify.search_track(access, song.query or "")

    async def _playlist(self, access: str, event_id: str, title: str) -> Playlist:
        """The event's playlist; made in the host's account the first time (under the lock)."""
        row = await run_in_session(
            self._engine, lambda session: session.get(EventPlaylist, event_id)
        )
        if row is not None:
            return Playlist(row.playlist_id, row.url)
        name = " ".join(title.split())[:MAX_TITLE] or "Party"
        made = await self._spotify.create_playlist(
            access, PLAYLIST_NAME.format(title=name), PLAYLIST_DESCRIPTION.format(title=name)
        )

        def save(session: Session) -> None:
            session.add(EventPlaylist(event_id=event_id, playlist_id=made.id, url=made.url))

        await run_in_session(self._engine, save)
        log.info("playlist made for an event")
        return made

    async def _has(self, event_id: str, track_id: str) -> bool:
        return (
            await run_in_session(
                self._engine, lambda session: session.get(EventTrack, (event_id, track_id))
            )
            is not None
        )

    async def _remember(self, event_id: str, track_id: str) -> None:
        """Never raises: the song is already in the playlist - "failed" would be false (a
        lost note only means the same song could be added once more)."""

        def save(session: Session) -> None:
            session.merge(EventTrack(event_id=event_id, track_id=track_id))

        try:
            await run_in_session(self._engine, save)
        except Exception as error:
            log.error("song not noted: error=%s", type(error).__name__)

    async def _count(self, event_id: str) -> int:
        return await run_in_session(
            self._engine,
            lambda session: len(
                session.exec(select(EventTrack).where(EventTrack.event_id == event_id)).all()
            ),
        )
