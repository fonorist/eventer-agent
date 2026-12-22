"""Spotify's Web API - only what the party playlist needs, acting as the host (the
bot's owner, connected once with /spotify; Spotify's Personal tier needs his Premium).

Endpoints as of Dec 2026 (Feb 2026 changelog): POST /me/playlists (POST /users/{id}/
playlists was removed), POST /playlists/{id}/items (/tracks was removed), GET /search
(limit at most 10), GET /tracks/{id}. Re-check the changelog when Spotify changes it.

Tokens are secrets: never logged, never put in an error's text (errors say where and
which status, nothing else).
"""

import base64
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import httpx2

AUTHORIZE_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
API_URL = "https://api.spotify.com/v1"
SCOPES = "playlist-modify-public playlist-modify-private"
TIMEOUT_SECONDS = 10.0
TRACK_ID_LENGTH = 22
SEARCH_LIMIT = 10  # Spotify's maximum since Feb 2026

MakeHttp = Callable[[], httpx2.AsyncClient]


def network_http() -> httpx2.AsyncClient:
    return httpx2.AsyncClient(timeout=TIMEOUT_SECONDS)


class SpotifyError(Exception):
    """Spotify said no, or answered something we can't read. `status` 0 = no usable
    answer: an odd body, or no answer at all (a network error or httpx's timeout - the
    request may still have been done by Spotify)."""

    def __init__(self, where: str, status: int, reason: str = "") -> None:
        super().__init__(f"Spotify {where}: status {status}")
        self.where = where
        self.status = status
        # Spotify's own short reason ("Insufficient client scope"): never our data or a
        # token - only letters, digits and plain punctuation, capped
        self.reason = reason


@dataclass(frozen=True)
class Track:
    id: str
    name: str
    artists: str

    @property
    def uri(self) -> str:
        return f"spotify:track:{self.id}"

    @property
    def label(self) -> str:
        return f"{self.name} – {self.artists}" if self.artists else self.name


@dataclass(frozen=True)
class Playlist:
    id: str
    url: str


@dataclass(frozen=True)
class Tokens:
    access: str = field(repr=False)
    # Spotify may send a NEW refresh token with a refresh (then the old one stops working)
    refresh: str | None = field(repr=False)
    expires_in: float


def _dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def track_of(value: object) -> Track | None:
    """A track object from Spotify's answer, read leniently (None if it isn't one)."""
    track = _dict(value)
    track_id, name = track.get("id"), track.get("name")
    if not isinstance(track_id, str) or len(track_id) != TRACK_ID_LENGTH:
        return None
    if not isinstance(name, str) or not name.strip():
        return None
    artists = track.get("artists")
    names = [
        artist["name"]
        for artist in (artists if isinstance(artists, list) else [])
        if isinstance(artist, dict) and isinstance(artist.get("name"), str)
    ]
    return Track(track_id, name.strip(), ", ".join(names))


class Spotify:
    """The bot's Spotify app (SPOTIFY_CLIENT_ID / SPOTIFY_CLIENT_SECRET)."""

    def __init__(
        self, client_id: str, client_secret: str, make_http: MakeHttp = network_http
    ) -> None:
        self._client_id = client_id
        self._secret = client_secret
        self._make_http = make_http

    def __repr__(self) -> str:  # never shows the secret
        return "Spotify(...)"

    # --- connecting the host's account (OAuth authorization code) -------------------------

    def authorize_url(self, redirect_uri: str, state: str) -> str:
        query = urlencode(
            {
                "response_type": "code",
                "client_id": self._client_id,
                "scope": SCOPES,
                "redirect_uri": redirect_uri,
                "state": state,
            }
        )
        return f"{AUTHORIZE_URL}?{query}"

    async def exchange(self, code: str, redirect_uri: str) -> Tokens:
        return await self._token(
            "exchange",
            {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri},
        )

    async def refresh(self, refresh_token: str) -> Tokens:
        return await self._token(
            "refresh", {"grant_type": "refresh_token", "refresh_token": refresh_token}
        )

    async def _token(self, where: str, form: dict[str, str]) -> Tokens:
        basic = base64.b64encode(f"{self._client_id}:{self._secret}".encode()).decode()
        try:
            async with self._make_http() as http:
                response = await http.post(
                    TOKEN_URL, data=form, headers={"Authorization": f"Basic {basic}"}
                )
        except httpx2.HTTPError:
            raise SpotifyError(where, 0) from None
        if response.status_code != 200:
            raise SpotifyError(where, response.status_code)
        body = _dict(_json(response))
        access, refresh = body.get("access_token"), body.get("refresh_token")
        expires_in = body.get("expires_in")
        if not isinstance(access, str) or not access:
            raise SpotifyError(where, 0)
        return Tokens(
            access=access,
            refresh=refresh if isinstance(refresh, str) and refresh else None,
            expires_in=float(expires_in) if isinstance(expires_in, int | float) else 3600.0,
        )

    # --- the calls, with an access token ---------------------------------------------------

    async def me(self, access: str) -> str | None:
        """The connected account's Spotify user id (None if Spotify doesn't say)."""
        body = await self._call(access, "GET", "/me", "me")
        user_id = body.get("id")
        return user_id if isinstance(user_id, str) and user_id else None

    async def search_tracks(self, access: str, query: str) -> list[Track]:
        """Up to SEARCH_LIMIT tracks, in Spotify's order. No `market`: with the host's
        token Spotify uses his account's country anyway, and `market=from_token` was
        refused (403, George's dev test 2026-12-22). Spotify's first result can be a
        popular neighbour ("Despacito" -> "Gasolina"): desk.py picks the best match by
        title (`best_match`)."""
        body = await self._call(
            access,
            "GET",
            "/search",
            "search",
            params={"q": query, "type": "track", "limit": SEARCH_LIMIT},
        )
        items = _dict(body.get("tracks")).get("items")
        tracks = [track_of(item) for item in (items if isinstance(items, list) else [])]
        return [track for track in tracks if track is not None]

    async def track(self, access: str, track_id: str) -> Track | None:
        try:
            body = await self._call(access, "GET", f"/tracks/{track_id}", "track")
        except SpotifyError as error:
            if error.status in (400, 404):  # no such track
                return None
            raise
        return track_of(body)

    async def create_playlist(self, access: str, name: str, description: str) -> Playlist:
        body = await self._call(
            access,
            "POST",
            "/me/playlists",
            "create playlist",
            json={"name": name, "description": description, "public": True},
        )
        playlist_id = body.get("id")
        url = _dict(body.get("external_urls")).get("spotify")
        if not isinstance(playlist_id, str) or not isinstance(url, str):
            raise SpotifyError("create playlist", 0)
        return Playlist(playlist_id, url)

    async def add(self, access: str, playlist_id: str, uri: str) -> None:
        await self._call(
            access, "POST", f"/playlists/{playlist_id}/items", "add", json={"uris": [uri]}
        )

    async def playlist_exists(self, access: str, playlist_id: str) -> bool:
        """GET /playlists/{id}: False only on a 404 - any other trouble raises."""
        try:
            await self._call(
                access, "GET", f"/playlists/{playlist_id}", "playlist", params={"fields": "id"}
            )
        except SpotifyError as error:
            if error.status == 404:
                return False
            raise
        return True

    async def remove(self, access: str, playlist_id: str, uri: str) -> None:
        """DELETE /playlists/{id}/items (the /tracks one was removed in Feb 2026); the body
        is `items` of `{uri}` - every copy of that song goes."""
        await self._call(
            access,
            "DELETE",
            f"/playlists/{playlist_id}/items",
            "remove",
            json={"items": [{"uri": uri}]},
        )

    async def _call(
        self, access: str, method: str, path: str, where: str, **kwargs: Any
    ) -> dict[str, Any]:
        try:
            async with self._make_http() as http:
                response = await http.request(
                    method, API_URL + path, headers={"Authorization": f"Bearer {access}"}, **kwargs
                )
        except httpx2.HTTPError:  # no answer: a POST may still have been done
            raise SpotifyError(where, 0) from None
        if response.status_code not in (200, 201):
            # Spotify's own reason, only for its 4xx answers ("Insufficient client scope"):
            # the one outside text allowed in our logs (CLAUDE.md)
            status = response.status_code
            reason = _reason(response) if 400 <= status < 500 else ""
            raise SpotifyError(where, status, reason)
        return _dict(_json(response))


REASON = re.compile(r"[^A-Za-z0-9 .,:;'()_-]")


def _reason(response: httpx2.Response) -> str:
    """Spotify's error message ({"error": {"message": ...}}), cleaned and capped."""
    error = _dict(_json(response)).get("error")
    message = error.get("message") if isinstance(error, dict) else error
    return REASON.sub("", message)[:120] if isinstance(message, str) else ""


def _json(response: httpx2.Response) -> object:
    try:
        return response.json()
    except ValueError:
        return None


WORD = re.compile(r"[^\W_]+", re.UNICODE)
# Version words in a title that a guest doesn't type: "Fly Me To The Moon - 2008 Remastered"
VERSION = re.compile(r"\s[-–]\s.*$|\([^)]*\)|\[[^\]]*\]")


def _words(text: str) -> list[str]:
    return WORD.findall(text.casefold())


def best_match(query: str, tracks: list[Track], *, strict: bool = False) -> Track | None:
    """The track whose TITLE best matches what was asked; the artist breaks ties, then
    Spotify's order. "despacito" -> Despacito, not the first result Gasolina. `strict`
    (removing a song): None unless a word of the title or artist was asked."""
    asked = _words(query)
    if not tracks or not asked:
        return None if strict or not tracks else tracks[0]
    wanted = set(asked)
    joined = " ".join(asked)

    def score(index: int, track: Track) -> float:
        title = " ".join(_words(VERSION.sub("", track.name))) or " ".join(_words(track.name))
        title_words, artist_words = set(title.split()), set(_words(track.artists))
        points = 0.0
        if title and (title in joined or joined in title):  # the whole title was asked
            points += 4
        points += 2 * len(wanted & title_words) / len(wanted)
        points += len(wanted & artist_words) / len(wanted)
        return points - index * 0.01  # Spotify's order breaks the rest

    index, best = max(enumerate(tracks), key=lambda pair: score(*pair))
    if strict and score(index, best) + index * 0.01 <= 0:
        return None
    return best
