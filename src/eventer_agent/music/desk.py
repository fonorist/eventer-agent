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
from sqlmodel import Session, col, select

from eventer_agent.agent.errors import where
from eventer_agent.crypto import TokenBox
from eventer_agent.db import EventPlaylist, EventTrack, SpotifyLink, run_in_session, utcnow
from eventer_agent.music.links import Expand, FetchTitle, Problem, Song, no_expand, read_song
from eventer_agent.music.spotify import (
    VERSION,
    Playlist,
    Spotify,
    SpotifyError,
    Track,
    best_match,
    words,
)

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
    "search_refused": "Spotify refused the search. Ask for a SPOTIFY link to the song (other "
    "links are searched too), or try again later.",
    "spotify_slow": "Spotify was too slow, and the song MAY already be in the playlist. Ask "
    "the person to check the playlist before asking again (so it isn't added twice).",
    "no_playlist": "There's no playlist yet: it's made with the first song.",
    "playlist_gone": "The playlist was deleted in Spotify, so there's nothing to take out. "
    "The next song makes a new one.",
    "nothing_to_remove": "There are no songs from this person to take out (each guest can "
    "remove the songs they added; the host any).",
    "no_such_song": "No song like that was added through the bot here. Ask which one - "
    "the 🎵 link shows the playlist.",
    "not_theirs": "Only the guest who added that song, or the host, can take it out.",
    "playlist_stuck": "Spotify refuses changes to this party's playlist although it's still "
    "there. Tell the host to check it in Spotify.",
    "which_one": "More than one song fits that - ask which one (see candidates).",
    "spotify_slow_remove": "Spotify was too slow, and the song MAY already be gone. Ask the "
    "person to check the playlist before asking again.",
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
                    revoked_at=None,
                    updated_at=utcnow(),
                )
            )

        await run_in_session(self._engine, save)
        self._access = _Access(tokens.access, self._now() + tokens.expires_in)

    async def connected(self) -> bool:
        """Is there a WORKING login: saved, and not refused by Spotify since (revoked)?"""
        link = await run_in_session(self._engine, lambda session: session.get(SpotifyLink, 1))
        return link is not None and link.revoked_at is None

    async def _mark_revoked(self) -> None:
        """Best effort: /spotify then offers the button instead of "already connected"."""

        def mark(session: Session) -> None:
            link = session.get(SpotifyLink, 1)
            if link is not None:
                link.revoked_at = utcnow()
                session.add(link)

        try:
            await run_in_session(self._engine, mark)
        except Exception as error:
            log.error("revoked login not noted: error=%s at %s", type(error).__name__, where(error))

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
                    await self._mark_revoked()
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

    async def add(
        self, *, event_id: str, title: str, song_text: str, added_by: int | None = None
    ) -> dict[str, Any]:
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
                try:
                    await self._spotify.add(access, playlist.id, track.uri)
                except SpotifyError as error:
                    if error.status != 404:
                        raise
                    # The host deleted the playlist in Spotify (George, 2026-12-22)? Only if
                    # Spotify CONFIRMS it (GET 404 too) - a 404 from a changed endpoint must
                    # never erase who added what. Then a new one, same name, once.
                    if await self._spotify.playlist_exists(access, playlist.id):
                        return self._stuck("add")
                    log.info("playlist gone in spotify: made again")
                    await self._forget_playlist(event_id)
                    playlist = await self._playlist(access, event_id, title)
                    await self._spotify.add(access, playlist.id, track.uri)
                await self._remember(event_id, track, added_by)  # best effort: it IS added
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
                log.error(
                    "spotify refused: where=%s status=403 reason=%s", error.where, error.reason
                )
                # only a refused CHANGE is about the host's account (Premium, his login)
                problem = "search_refused" if error.where == "search" else "spotify_refused"
                return {"error": PROBLEMS[problem]}
            changes = ("add", "create playlist", "remove")
            unclear = error.status == 0 or (error.status >= 500 and error.where != "search")
            if unclear and error.where in changes:
                # no (clear) answer to a change: Spotify may have done it - a gateway timeout
                # can come after the song was saved (never a plain "try again")
                log.warning("spotify gave no answer: where=%s", error.where)
                slow = "spotify_slow_remove" if error.where == "remove" else "spotify_slow"
                return {"error": PROBLEMS[slow]}
            log.warning(
                "spotify failed: where=%s status=%s reason=%s",
                error.where,
                error.status,
                error.reason,
            )
            return {"error": PROBLEMS["spotify_down"]}
        except TimeoutError:  # maybe mid-add: never a plain "try again" (CLAUDE.md)
            log.warning("spotify too slow")
            return {"error": PROBLEMS["spotify_slow"]}

    async def remove(
        self, *, event_id: str, song_text: str, removed_by: int | None, is_host: bool
    ) -> dict[str, Any]:
        """Take a song the bot added out of the event's playlist. Whoever added it may, and
        the event's host (any song). `song_text` empty = the last song this person added.
        Only songs the bot added: anything else, the host removes in Spotify himself."""
        rows = await run_in_session(
            self._engine,
            lambda session: list(
                session.exec(select(EventTrack).where(EventTrack.event_id == event_id)).all()
            ),
        )
        if removed_by is None:  # nobody known: NULL rows are /forget-cleared, never "theirs"
            return {"error": PROBLEMS["nothing_to_remove"]}
        own = [row for row in rows if row.added_by == removed_by]
        if not song_text.strip():  # "the last one I added": their OWN, the host's too
            if not own:
                return {"error": PROBLEMS["nothing_to_remove"]}
            row = max(own, key=lambda row: row.added_at)
        else:
            named = _rows_named(song_text, rows)
            if not named:
                return {"error": PROBLEMS["no_such_song"]}
            if not is_host:  # a guest can only take out their own: offer only those
                # none of theirs: keep one, only so the check below says "not theirs"
                named = [row for row in named if row.added_by == removed_by] or named[:1]
            exact = [row for row in named if _title_words(row) == set(words(song_text)) - FILLER]
            if len(named) > 1 and len(exact) == 1:  # "love story" beats "Love"
                named = exact
            if len(named) > 1:  # "love": Love Story AND Lovely - never pick one by guess
                return {
                    "error": PROBLEMS["which_one"],
                    "candidates": [r.label for r in named],
                }
            row = named[0]
            if not is_host and row.added_by != removed_by:
                return {"error": PROBLEMS["not_theirs"]}

        async def work() -> dict[str, Any]:
            access = await self._token()
            async with self._event_lock(event_id):
                playlist = await run_in_session(
                    self._engine, lambda session: session.get(EventPlaylist, event_id)
                )
                if playlist is None:
                    return {"error": PROBLEMS["no_playlist"]}
                try:
                    await self._spotify.remove(
                        access, playlist.playlist_id, f"spotify:track:{row.track_id}"
                    )
                except SpotifyError as error:
                    if error.status != 404:
                        raise
                    if await self._spotify.playlist_exists(access, playlist.playlist_id):
                        return self._stuck("remove")
                    await self._forget_playlist(event_id)  # deleted in Spotify: nothing left
                    return {"error": PROBLEMS["playlist_gone"]}
                await self._forget_track(event_id, row.track_id)
            return {"removed": row.label or row.track_id, "playlist_url": playlist.url}

        return await self._guarded(work)

    @staticmethod
    def _stuck(where: str) -> dict[str, Any]:
        """A 404 on a change, yet GET says the playlist is there: not "try again" - it won't
        pass by itself (review)."""
        log.error("playlist refuses: where=%s status=404 though it exists", where)
        return {"error": PROBLEMS["playlist_stuck"]}

    async def _forget_playlist(self, event_id: str) -> None:
        """The event's playlist is gone in Spotify: forget it and its songs (the next song
        makes a new one)."""

        def drop(session: Session) -> None:
            session.execute(delete(EventTrack).where(col(EventTrack.event_id) == event_id))
            session.execute(delete(EventPlaylist).where(col(EventPlaylist.event_id) == event_id))

        await run_in_session(self._engine, drop)

    async def _forget_track(self, event_id: str, track_id: str) -> None:
        """Best effort, like _remember: it IS gone from the playlist."""

        def drop(session: Session) -> None:
            row = session.get(EventTrack, (event_id, track_id))
            if row is not None:
                session.delete(row)

        try:
            await run_in_session(self._engine, drop)
        except Exception as error:
            log.error("removal not noted: error=%s at %s", type(error).__name__, where(error))

    async def _find(self, access: str, song: Song) -> Track | None:
        if song.spotify_id is not None:
            return await self._spotify.track(access, song.spotify_id)
        query = song.query or ""
        return best_match(query, await self._spotify.search_tracks(access, query))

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

    async def _remember(self, event_id: str, track: Track, added_by: int | None) -> None:
        """Never raises: the song is already in the playlist - "failed" would be false (a
        lost note only means the same song could be added once more)."""

        def save(session: Session) -> None:
            session.merge(
                EventTrack(
                    event_id=event_id, track_id=track.id, label=track.label, added_by=added_by
                )
            )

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


def _split(label: str) -> tuple[str, str]:
    """ "Despacito – Luis Fonsi" -> (title, artists)."""
    name, _, artists = label.partition(" – ")
    return name, artists


# Words that name no song ("remove THE song", "убери ЭТУ песню") - never a match by themselves
FILLER = frozenset(
    {
        *("the", "a", "an", "of", "my", "this", "that", "song", "track", "please"),
        *("remove", "take", "out", "эту", "эта", "этот", "песню", "песня", "трек"),
        *("убери", "удали", "את", "השיר", "הזה", "שיר"),
    }
)


def _rows_named(song_text: str, rows: list[EventTrack]) -> list[EventTrack]:
    """The added songs `song_text` names WHOLE: every real word of the song's title (version
    and filler words aside), or of one of its artists, was asked. "despacito" and "ed sheeran"
    fit; "love" does not fit Love Story, "the" fits nothing, and a name of filler words only
    ("The The") fits nothing either. Removing is at once, so never "the closest" (review).
    Several fits come back, oldest first - the caller asks which one."""
    asked = set(words(song_text))
    if not asked - FILLER:
        return []

    def named(row: EventTrack) -> bool:
        _, artists = _split(row.label)
        names = [_title_words(row), *(set(words(a)) - FILLER for a in artists.split(", "))]
        return any(name and name <= asked for name in names)

    return sorted((row for row in rows if named(row)), key=lambda row: row.added_at)


def _title_words(row: EventTrack) -> set[str]:
    """The title's real words: version words ("- 2008 Remastered") and fillers aside."""
    title, _ = _split(row.label)
    return set(words(VERSION.sub("", title))) - FILLER
