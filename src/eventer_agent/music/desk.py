"""The party playlist (S1): one Spotify playlist per event, in the host's account, made
on the first song and named after the event. Songs are added at once (no Confirm: it's
harmless), and the same song isn't added twice to one event.

The host's refresh token is kept encrypted (SpotifyLink); the access token (1 hour) only
in memory. Locks: one per event (two first songs at the same moment must not make two
playlists) and one for the token (one refresh at a time) - other events never wait.
Every call has one time limit (MUSIC_SECONDS), inside the answer's own.

Everything here talks to Spotify as the HOST. Who may ask is checked before
(music/tools.py asks eventer-mcp, as the guest AND as the host).
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from weakref import WeakValueDictionary

import anyio
from sqlalchemy import Engine, delete
from sqlmodel import Session, select

from eventer_agent.agent.errors import where
from eventer_agent.crypto import TokenBox
from eventer_agent.db import EventPlaylist, EventTrack, SpotifyLink, run_in_session, utcnow
from eventer_agent.music.links import Expand, FetchTitle, Problem, Song, no_expand, read_song
from eventer_agent.music.spotify import Playlist, Spotify, SpotifyError, Track

log = logging.getLogger(__name__)

EARLY_REFRESH_SECONDS = 60.0
MUSIC_SECONDS = 25.0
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
    "not_connected": "Spotify isn't connected (or not any more): the host needs to send "
    "/spotify to the bot. Songs can't be added until then.",
    "spotify_refused": "Spotify refused (the host's Spotify may need Premium, or connecting "
    "again with /spotify). Songs can't be added until the host fixes it.",
    "spotify_down": "Spotify didn't answer - try again in a minute.",
    "spotify_slow": "Spotify was too slow, and the song MAY already be in the playlist. Ask "
    "the person to check the playlist before asking again (so it isn't added twice).",
    "no_playlist": "There's no playlist yet: it's made with the first song.",
}


class NotConnected(Exception):
    """The host never connected, or Spotify refused the saved refresh token (revoked)."""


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
        expand: Expand = no_expand,
    ) -> None:
        self._engine = engine
        self._box = box
        self._spotify = spotify
        self._fetch_title = fetch_title
        self._expand = expand
        self._now = now
        self._access: _Access | None = None
        self._token_lock = anyio.Lock()
        self._event_locks: WeakValueDictionary[str, anyio.Lock] = WeakValueDictionary()

    # --- the host's account ----------------------------------------------------------------

    async def connect(self, code: str, redirect_uri: str) -> None:
        """After /spotify: Spotify's code -> tokens; the refresh token is kept encrypted.
        Global, not per chat (so no chat lock): there's one Spotify login for the whole
        bot. A rare race is accepted (one host): a DIFFERENT account connecting while a
        song is being added can let that add save its old playlist row again.
        Connecting the SAME account again (the usual case: a revoked login) keeps the
        playlists - the guests' links keep working. A DIFFERENT account couldn't change
        them, so then they're forgotten and the next song makes new ones. Unknown accounts
        (Spotify didn't say) keep them: a wrong guess there only shows as "Spotify
        refused". Raises SpotifyError if Spotify refuses the code."""
        tokens = await self._spotify.exchange(code, redirect_uri)
        if tokens.refresh is None:
            raise SpotifyError("exchange", 0)
        try:
            account = await self._spotify.me(tokens.access)
        except SpotifyError:  # best effort: an unknown account keeps the playlists
            account = None
        locked = self._box.lock(tokens.refresh)

        def save(session: Session) -> None:
            old = session.get(SpotifyLink, 1)
            if old is not None and account and old.spotify_user_id not in (None, account):
                session.execute(delete(EventTrack))
                session.execute(delete(EventPlaylist))
            session.merge(
                SpotifyLink(
                    id=1,
                    refresh_token_encrypted=locked,
                    spotify_user_id=account or (old.spotify_user_id if old else None),
                    updated_at=utcnow(),
                )
            )

        await run_in_session(self._engine, save)
        self._access = _Access(tokens.access, self._now() + tokens.expires_in)

    async def connected(self) -> bool:
        """Has the host connected Spotify (a saved login; it may still be refused later)?"""
        link = await run_in_session(self._engine, lambda session: session.get(SpotifyLink, 1))
        return link is not None

    async def _save_refresh(self, refresh: str) -> None:
        locked = self._box.lock(refresh)

        def save(session: Session) -> None:
            link = session.get(SpotifyLink, 1)
            if link is not None:  # keeps whose account it is
                link.refresh_token_encrypted = locked
                link.updated_at = utcnow()
                session.add(link)

        await run_in_session(self._engine, save)

    async def _token(self) -> str:
        """A working access token. Raises NotConnected (never connected, or the refresh
        token was refused) or SpotifyError (Spotify trouble)."""
        async with self._token_lock:
            access = self._access
            if access and access.expires_at - EARLY_REFRESH_SECONDS > self._now():
                return access.token
            link = await run_in_session(self._engine, lambda session: session.get(SpotifyLink, 1))
            if link is None:
                raise NotConnected
            try:
                tokens = await self._spotify.refresh(self._box.unlock(link.refresh_token_encrypted))
            except SpotifyError as error:
                if error.status in (400, 401):  # invalid_grant: revoked, or another app
                    log.error("spotify refused the saved login: status=%s", error.status)
                    raise NotConnected from None
                raise
            if tokens.refresh is not None:  # Spotify rotated it: the old one stops working
                await self._save_refresh(tokens.refresh)
            self._access = _Access(tokens.access, self._now() + tokens.expires_in)
            return tokens.access

    def _event_lock(self, event_id: str) -> anyio.Lock:
        lock = self._event_locks.get(event_id)
        if lock is None:
            lock = anyio.Lock()
            self._event_locks[event_id] = lock
        return lock

    # --- what guests ask for ---------------------------------------------------------------

    async def add(self, *, event_id: str, title: str, song_text: str) -> dict[str, Any]:
        """Add a song to the event's playlist. A result for Claude (never raises for a
        Spotify problem: it says so in `error`)."""
        song = await read_song(song_text, self._fetch_title, self._expand)
        if not isinstance(song, Song):
            return {"error": PROBLEMS[song]}

        async def work() -> dict[str, Any]:
            access = await self._token()
            track = await self._find(access, song)
            if track is None:
                return {"error": PROBLEMS["not_found"], "searched_for": song.query}
            async with self._event_lock(event_id):
                playlist = await self._playlist(access, event_id, title)
                if await self._has(event_id, track.id):
                    return {"already_in_playlist": track.label, "playlist_url": playlist.url}
                await self._spotify.add(access, playlist.id, track.uri)
                await self._remember(event_id, track.id)  # best effort: it IS added
            result: dict[str, Any] = {"added": track.label, "playlist_url": playlist.url}
            if song.query:
                result["searched_for"] = song.query  # so Claude can say what it looked for
            return result

        return await self._guarded(work)

    async def playlist(self, *, event_id: str) -> dict[str, Any]:
        """The event's playlist link and its song count - READ only (no Spotify call):
        the playlist is made with the first song."""
        row = await run_in_session(
            self._engine, lambda session: session.get(EventPlaylist, event_id)
        )
        if row is None:
            return {"no_playlist": PROBLEMS["no_playlist"]}
        return {"playlist_url": row.url, "songs_added": await self._count(event_id)}

    async def _guarded(self, work: Callable[[], Any]) -> dict[str, Any]:
        """One time limit; Spotify's problems in plain words, the lasting ones logged as
        errors (George should hear about them, guests can't fix them)."""
        try:
            with anyio.fail_after(MUSIC_SECONDS):
                return await work()
        except NotConnected:
            return {"error": PROBLEMS["not_connected"]}
        except SpotifyError as error:
            if error.status in (401, 403):
                self._access = None  # maybe revoked: the next call refreshes again
            if error.status == 403:
                log.error("spotify refused: where=%s status=403", error.where)
                return {"error": PROBLEMS["spotify_refused"]}
            unclear = error.status == 0 or (error.status >= 500 and error.where == "add")
            if unclear and error.where in ("add", "create playlist"):
                # no (clear) answer to a change: Spotify may have done it - a gateway timeout
                # can come after the song was saved (never a plain "try again")
                log.warning("spotify gave no answer: where=%s", error.where)
                return {"error": PROBLEMS["spotify_slow"]}
            log.warning("spotify failed: where=%s status=%s", error.where, error.status)
            return {"error": PROBLEMS["spotify_down"]}
        except TimeoutError:  # maybe mid-add: never a plain "try again" (CLAUDE.md)
            log.warning("spotify too slow")
            return {"error": PROBLEMS["spotify_slow"]}

    async def _find(self, access: str, song: Song) -> Track | None:
        if song.spotify_id is not None:
            return await self._spotify.track(access, song.spotify_id)
        return await self._spotify.search_track(access, song.query or "")

    async def _playlist(self, access: str, event_id: str, title: str) -> Playlist:
        """The event's playlist; made in the host's account the first time (under the
        event's lock)."""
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
            log.error("song not noted: error=%s at %s", type(error).__name__, where(error))

    async def _count(self, event_id: str) -> int:
        return await run_in_session(
            self._engine,
            lambda session: len(
                session.exec(select(EventTrack).where(EventTrack.event_id == event_id)).all()
            ),
        )
