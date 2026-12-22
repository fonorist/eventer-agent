"""Which song a guest means, and reading a link's title (only from the allowed sites)."""

from typing import Any

import httpx2
import pytest
from pytest_check import check

from eventer_agent.music.links import LinkReader, Song, clean_title, read_song

pytestmark = pytest.mark.anyio

TRACK = "4uLU6hMCjMI75M1A2tKUQC"


async def _no_fetch(url: str) -> str | None:
    raise AssertionError(f"fetched {url}")


@pytest.mark.parametrize(
    "text",
    [
        f"https://open.spotify.com/track/{TRACK}",
        f"https://open.spotify.com/track/{TRACK}?si=abc123",
        f"https://open.spotify.com/intl-ru/track/{TRACK}",
        f"https://open.spotify.com/intl-pt-br/track/{TRACK}",
        f"spotify:track:{TRACK}",
        f"add this please https://open.spotify.com/track/{TRACK} thanks",
    ],
    ids=["plain", "si", "intl", "intl-region", "uri", "in a sentence"],
)
async def test_a_spotify_track_link_is_used_as_it_is(text: str) -> None:
    assert await read_song(text, _no_fetch) == Song(spotify_id=TRACK)


async def test_plain_words_are_searched_for() -> None:
    assert await read_song("  Despacito   Luis Fonsi ", _no_fetch) == Song(
        query="Despacito Luis Fonsi"
    )


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("https://open.spotify.com/album/1A2GTWGtFfWp7KSQTwWOyo", "not_a_song"),
        ("https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M", "not_a_song"),
        ("https://spotify.link/abc", "not_a_song"),
        ("http://169.254.169.254/latest/meta-data", "unknown_site"),
        ("https://example.com/song", "unknown_site"),
        ("   ", "empty"),
    ],
    ids=["album", "playlist", "short link", "internal address", "other site", "blank"],
)
async def test_what_isnt_a_song_is_said_and_nothing_is_fetched(text: str, problem: str) -> None:
    assert await read_song(text, _no_fetch) == problem


async def test_words_next_to_an_unknown_link_are_searched_for() -> None:
    assert await read_song("Despacito https://example.com/x", _no_fetch) == Song(query="Despacito")


async def test_a_music_site_link_is_read_by_its_title() -> None:
    # Arrange
    asked: list[str] = []

    async def fetch(url: str) -> str | None:
        asked.append(url)
        return "Luis Fonsi - Despacito ft. Daddy Yankee (Official Music Video)"

    # Act
    song = await read_song("https://youtu.be/kJQP7kiw5Fk).", fetch)

    # Assert - the trailing punctuation isn't part of the link
    with check:
        assert asked == ["https://youtu.be/kJQP7kiw5Fk"]
    with check:
        assert song == Song(query="Luis Fonsi Despacito ft. Daddy Yankee")


async def test_a_link_without_a_title_says_so() -> None:
    async def fetch(url: str) -> str | None:
        return None

    assert await read_song("https://music.apple.com/il/album/x/1?i=2", fetch) == "no_title"


@pytest.mark.parametrize(
    ("title", "query"),
    [
        ("Despacito by Luis Fonsi on Apple Music", "Despacito Luis Fonsi"),
        (
            "Rick Astley - Never Gonna Give You Up [4K Remaster] - YouTube",
            "Rick Astley Never Gonna Give You Up",
        ),
        ("Queen – Bohemian Rhapsody (Official Video Remastered)", "Queen Bohemian Rhapsody"),
        ("Земфира — Хочешь? (клип)", "Земфира Хочешь?"),
        ("Song &amp; Dance by Band on SoundCloud", "Song & Dance Band"),
    ],
    ids=["apple", "youtube tail", "official video", "russian clip", "entities"],
)
def test_a_title_is_cleaned_for_the_search(title: str, query: str) -> None:
    assert clean_title(title) == query


def _reader(handler: Any) -> LinkReader:
    return LinkReader(lambda: httpx2.AsyncClient(transport=httpx2.MockTransport(handler)))


async def test_youtube_titles_come_from_its_oembed() -> None:
    # Arrange
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json={"title": "Artist - Song", "author_name": "x"})

    # Act
    title = await _reader(handler).title("https://music.youtube.com/watch?v=abc")

    # Assert - asked YouTube itself, for the www form of the link
    with check:
        assert title == "Artist - Song"
    with check:
        assert (seen[0].url.host, seen[0].url.params["url"]) == (
            "www.youtube.com",
            "https://www.youtube.com/watch?v=abc",
        )


async def test_a_page_title_comes_from_og_title() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        page = '<html><head><meta property="og:title" content="Song by Artist"></head>'
        return httpx2.Response(200, text=page)

    assert await _reader(handler).title("https://music.apple.com/il/song/x/1") == "Song by Artist"


async def test_a_redirect_on_the_allowed_sites_is_followed() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "link.deezer.com":
            return httpx2.Response(302, headers={"location": "https://www.deezer.com/track/1"})
        return httpx2.Response(200, text="<title>Song - Artist</title>")

    assert await _reader(handler).title("https://link.deezer.com/s/abc") == "Song - Artist"


@pytest.mark.parametrize(
    "location",
    ["http://169.254.169.254/", "https://evil.example/", "http://www.deezer.com/track/1"],
    ids=["internal", "other host", "plain http"],
)
async def test_a_redirect_off_the_allowed_sites_is_never_followed(location: str) -> None:
    # Arrange
    hosts: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        hosts.append(request.url.host)
        return httpx2.Response(302, headers={"location": location})

    # Act
    title = await _reader(handler).title("https://link.deezer.com/s/abc")

    # Assert
    assert (title, hosts) == (None, ["link.deezer.com"])


async def test_redirects_stop_after_a_few() -> None:
    calls = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        return httpx2.Response(302, headers={"location": "https://www.deezer.com/again"})

    assert (await _reader(handler).title("https://www.deezer.com/track/1"), calls) == (None, 4)


async def test_a_huge_page_is_read_only_up_to_the_cap() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=b"x" * 2_000_000 + b"<title>late</title>")

    assert await _reader(handler).title("https://soundcloud.com/a/b") is None


@pytest.mark.parametrize("error", [httpx2.ConnectError("down"), httpx2.ReadTimeout("slow")])
async def test_a_site_that_fails_is_just_no_title(error: Exception) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise error

    assert await _reader(handler).title("https://youtu.be/x") is None
