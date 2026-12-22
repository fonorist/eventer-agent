"""What song a guest means: a name ("Despacito"), or a link from a music service.

- a Spotify track link (or spotify:track:<id>) is used as it is;
- a YouTube link: its title from YouTube's oEmbed (no key needed);
- Apple Music, Yandex Music, Deezer, SoundCloud, Shazam: the page's og:title;
then the title is cleaned ("(Official Video)", "on Apple Music"...) and searched on
Spotify. Only these sites are ever fetched (SECURITY: a guest's link must not make the
bot fetch anything else - no internal addresses, no redirects to other hosts), with a
short timeout and a size cap.
"""

import html
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urljoin, urlsplit

import anyio
import httpx2

FETCH_SECONDS = 6.0
MAX_PAGE_BYTES = 512_000
MAX_REDIRECTS = 3
MAX_QUERY = 200

SPOTIFY_TRACK = re.compile(
    r"(?:(?:https?://)?open\.spotify\.com/(?:intl-[a-z]{2}(?:-[a-z]{2,4})?/)?track/|spotify:track:)"
    r"([A-Za-z0-9]{22})",
    re.IGNORECASE,
)
SPOTIFY_HOSTS = frozenset({"open.spotify.com"})
# The Spotify app's share links: they redirect to open.spotify.com/track/<id>
SPOTIFY_SHORT_HOSTS = frozenset({"spotify.link", "spotify.app.link"})
YOUTUBE_HOSTS = frozenset(
    {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"}
)
PAGE_HOSTS = frozenset(
    {
        "music.apple.com",
        "music.yandex.ru",
        "music.yandex.com",
        "music.yandex.by",
        "music.yandex.kz",
        "deezer.com",
        "www.deezer.com",
        "link.deezer.com",
        "soundcloud.com",
        "m.soundcloud.com",
        "on.soundcloud.com",
        "shazam.com",
        "www.shazam.com",
    }
)
URL = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
# A value in matching quotes: "Don't Stop Me Now" keeps its apostrophe
OG_TITLE = re.compile(
    r"<meta\s[^>]{0,300}?(?:property|name)\s*=\s*([\"'])og:title\1[^>]{0,300}?content\s*=\s*"
    r"([\"'])(.{0,500}?)\2"
    r"|<meta\s[^>]{0,300}?content\s*=\s*([\"'])(.{0,500}?)\4[^>]{0,300}?"
    r"(?:property|name)\s*=\s*([\"'])og:title\6",
    re.IGNORECASE | re.DOTALL,
)
HTML_TITLE = re.compile(r"<title[^>]*>([^<]+)</title>", re.IGNORECASE)
# Words in brackets that are about the video, not the song
NOISE_IN_BRACKETS = re.compile(
    r"[\(\[][^\)\]]*\b(official|video|audio|lyrics?|lyric video|visualizer|hd|4k|hq|clip|"
    r"клип|премьера|mv)\b[^\)\]]*[\)\]]",
    re.IGNORECASE,
)
SITE_TAILS = re.compile(
    r"\s*(?:[-|–—]\s*(?:YouTube|YouTube Music|SoundCloud|Deezer|Shazam|Яндекс Музыка)"
    r"|\bon Apple Music|\bon Deezer|\bon SoundCloud|\bon Shazam)\s*$",
    re.IGNORECASE,
)

Problem = Literal["not_a_song", "unknown_site", "no_title", "empty"]
FetchTitle = Callable[[str], Awaitable[str | None]]
Expand = Callable[[str], Awaitable[str | None]]  # a short link -> where it points


async def no_expand(url: str) -> str | None:
    return None


@dataclass(frozen=True)
class Song:
    """A Spotify track id, or words to search for."""

    spotify_id: str | None = None
    query: str | None = None


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def clean_title(title: str) -> str:
    """A page or video title -> words Spotify search finds the song by."""
    text = html.unescape(" ".join(title.split()))
    text = SITE_TAILS.sub("", text)
    text = NOISE_IN_BRACKETS.sub(" ", text)
    text = re.sub(r"\s+by\s+", " ", text)  # "Song by Artist" (Apple, SoundCloud)
    text = re.sub(r"\s*[-–—|:]\s*", " ", text)  # "Artist - Song" -> "Artist Song"
    return " ".join(text.split())[:MAX_QUERY]


async def read_song(
    text: str, fetch_title: FetchTitle, expand: Expand = no_expand
) -> Song | Problem:
    """What `text` (a guest's words or link) asks for."""
    if match := SPOTIFY_TRACK.search(text):
        return Song(spotify_id=match.group(1))
    url_match = URL.search(text)
    if url_match is not None and host_of(url_match.group(0)) in SPOTIFY_SHORT_HOSTS:
        target = await expand(url_match.group(0).rstrip(".,!?)"))
        found = SPOTIFY_TRACK.search(target or "")
        return Song(spotify_id=found.group(1)) if found else "not_a_song"
    if url_match is None:
        query = " ".join(text.split())[:MAX_QUERY]
        return Song(query=query) if query else "empty"
    url = url_match.group(0).rstrip(".,!?)")
    host = host_of(url)
    if host in SPOTIFY_HOSTS:
        return "not_a_song"  # an album, a playlist, an artist - or a short link we don't open
    if host not in YOUTUBE_HOSTS and host not in PAGE_HOSTS:
        words = " ".join(URL.sub(" ", text).split())  # "Despacito <odd link>": the words
        return Song(query=words[:MAX_QUERY]) if words else "unknown_site"
    title = await fetch_title(url)
    query = clean_title(title) if title else ""
    return Song(query=query) if query else "no_title"


MakeHttp = Callable[[], httpx2.AsyncClient]


def network_http() -> httpx2.AsyncClient:
    return httpx2.AsyncClient(timeout=FETCH_SECONDS, follow_redirects=False)


async def _read_capped(response: httpx2.Response) -> bytes:
    """At most MAX_PAGE_BYTES of a streamed body."""
    page = b""
    async for chunk in response.aiter_bytes():
        page += chunk
        if len(page) >= MAX_PAGE_BYTES:
            break
    return page[:MAX_PAGE_BYTES]


class LinkReader:
    """Reads a music link's title from the allowed sites only."""

    def __init__(self, make_http: MakeHttp = network_http) -> None:
        self._make_http = make_http

    async def title(self, url: str) -> str | None:
        """None when the site gives no title (or refuses, or is slow). Never raises for a
        network problem: a link we can't read is just "no title". One time limit for the
        whole read (httpx's timeout is per step: a site trickling bytes could hold it)."""
        try:
            with anyio.fail_after(FETCH_SECONDS * 2):
                if host_of(url) in YOUTUBE_HOSTS:
                    return await self._youtube(url)
                return await self._page_title(url)
        except (httpx2.HTTPError, ValueError, UnicodeError, TimeoutError):
            return None

    async def expand(self, url: str) -> str | None:
        """Where a Spotify share link (spotify.link/...) points: its redirect, read but
        never followed - or, when the link service answers with a page instead (Branch.io
        sometimes does, with a script redirect), the first open.spotify.com track link in
        that page. Only a track link is ever used from it (read_song checks)."""
        if host_of(url) not in SPOTIFY_SHORT_HOSTS or urlsplit(url).scheme != "https":
            return None
        try:
            with anyio.fail_after(FETCH_SECONDS):
                async with self._make_http() as http, http.stream("GET", url) as response:
                    if response.is_redirect:
                        return response.headers.get("location")
                    if response.status_code != 200:
                        return None
                    page = await _read_capped(response)
        except (httpx2.HTTPError, ValueError, TimeoutError):
            return None
        found = SPOTIFY_TRACK.search(page.decode("utf-8", errors="replace"))
        return found.group(0) if found else None

    async def _youtube(self, url: str) -> str | None:
        watch = url.replace("music.youtube.com", "www.youtube.com", 1)
        async with self._make_http() as http:
            response = await http.get(
                "https://www.youtube.com/oembed", params={"url": watch, "format": "json"}
            )
        if response.status_code != 200:
            return None
        body = response.json()
        title = body.get("title") if isinstance(body, dict) else None
        return title if isinstance(title, str) else None

    async def _page_title(self, url: str) -> str | None:
        async with self._make_http() as http:
            for _ in range(MAX_REDIRECTS + 1):
                if host_of(url) not in PAGE_HOSTS or urlsplit(url).scheme != "https":
                    return None  # a redirect off the allowed sites (or to plain http)
                async with http.stream("GET", url, headers={"User-Agent": "Mozilla/5.0"}) as r:
                    if r.is_redirect:
                        url = urljoin(url, r.headers.get("location", ""))
                        continue
                    if r.status_code != 200:
                        return None
                    page = await _read_capped(r)
                text = page.decode("utf-8", errors="replace")
                if match := OG_TITLE.search(text):
                    return match.group(3) or match.group(5)
                if match := HTML_TITLE.search(text):
                    return match.group(1)
                return None
        return None
