"""The Spotify client: the right endpoints (2026 rules), lenient reading, no secrets shown."""

import base64
import json
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from pytest_check import check

from eventer_agent.music.spotify import Playlist, Spotify, SpotifyError, Track, best_match

pytestmark = pytest.mark.anyio

TRACK_ID = "4uLU6hMCjMI75M1A2tKUQC"
TRACK_JSON = {"id": TRACK_ID, "name": "Despacito", "artists": [{"name": "Luis Fonsi"}]}


def _spotify(handler: Any) -> tuple[Spotify, list[httpx2.Request]]:
    seen: list[httpx2.Request] = []

    def record(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return handler(request)

    make = lambda: httpx2.AsyncClient(transport=httpx2.MockTransport(record))  # noqa: E731
    return Spotify("client-id", "client-secret-value", make), seen


def test_the_login_link_asks_only_for_playlist_changes() -> None:
    # Act
    url = Spotify("client-id", "s").authorize_url("https://bot/spotify/callback", "123.sig")

    # Assert
    parts = urlsplit(url)
    query = {key: values[0] for key, values in parse_qs(parts.query).items()}
    assert (parts.netloc, query) == (
        "accounts.spotify.com",
        {
            "response_type": "code",
            "client_id": "client-id",
            "scope": "playlist-modify-public playlist-modify-private",
            "redirect_uri": "https://bot/spotify/callback",
            "state": "123.sig",
        },
    )


async def test_the_code_is_exchanged_with_the_apps_credentials() -> None:
    # Arrange
    spotify, seen = _spotify(
        lambda r: httpx2.Response(
            200, json={"access_token": "acc", "refresh_token": "ref", "expires_in": 3600}
        )
    )

    # Act
    tokens = await spotify.exchange("the-code", "https://bot/spotify/callback")

    # Assert
    sent = seen[0]
    basic = base64.b64encode(b"client-id:client-secret-value").decode()
    with check:
        assert (tokens.access, tokens.refresh, tokens.expires_in) == ("acc", "ref", 3600.0)
    with check:
        assert sent.headers["Authorization"] == f"Basic {basic}"
    with check:
        assert parse_qs(sent.content.decode()) == {
            "grant_type": ["authorization_code"],
            "code": ["the-code"],
            "redirect_uri": ["https://bot/spotify/callback"],
        }


async def test_a_refresh_without_a_new_refresh_token_keeps_the_old_one() -> None:
    spotify, _ = _spotify(lambda r: httpx2.Response(200, json={"access_token": "acc"}))

    tokens = await spotify.refresh("old")

    assert (tokens.access, tokens.refresh, tokens.expires_in) == ("acc", None, 3600.0)


@pytest.mark.parametrize(
    ("status", "body"), [(400, {"error": "invalid_grant"}), (200, {"no": "token"})]
)
async def test_a_refused_token_raises_without_showing_secrets(status: int, body: Any) -> None:
    # Arrange
    spotify, _ = _spotify(lambda r: httpx2.Response(status, json=body))

    # Act
    with pytest.raises(SpotifyError) as raised:
        await spotify.refresh("the-refresh-token")

    # Assert
    shown = str(raised.value) + repr(spotify)
    with check:
        assert "the-refresh-token" not in shown and "client-secret-value" not in shown
    with check:
        assert raised.value.status == (status if status != 200 else 0)


async def test_search_asks_for_ten_tracks() -> None:
    # Arrange
    spotify, seen = _spotify(
        lambda r: httpx2.Response(200, json={"tracks": {"items": [TRACK_JSON]}})
    )

    # Act
    tracks = await spotify.search_tracks("acc", "despacito")

    # Assert - up to 10 (Spotify's maximum); no market (it was refused)
    with check:
        assert tracks == [Track(TRACK_ID, "Despacito", "Luis Fonsi")]
    with check:
        assert (seen[0].url.path, dict(seen[0].url.params), seen[0].headers["Authorization"]) == (
            "/v1/search",
            {"q": "despacito", "type": "track", "limit": "10"},
            "Bearer acc",
        )


@pytest.mark.parametrize(
    "body",
    [{}, {"tracks": {"items": []}}, {"tracks": {"items": [{"id": "short", "name": "x"}]}}],
    ids=["nothing", "no items", "odd track"],
)
async def test_search_without_a_usable_track_is_none(body: Any) -> None:
    spotify, _ = _spotify(lambda r: httpx2.Response(200, json=body))
    assert await spotify.search_tracks("acc", "x") == []


async def test_a_track_by_id_and_a_missing_one() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith(TRACK_ID):
            return httpx2.Response(200, json=TRACK_JSON)
        return httpx2.Response(404)

    spotify, _ = _spotify(handler)

    with check:
        assert await spotify.track("acc", TRACK_ID) == Track(TRACK_ID, "Despacito", "Luis Fonsi")
    with check:
        assert await spotify.track("acc", "0" * 22) is None


async def test_a_playlist_is_made_for_the_current_user_and_public() -> None:
    # Arrange - POST /users/{id}/playlists was removed in Feb 2026
    spotify, seen = _spotify(
        lambda r: httpx2.Response(
            201, json={"id": "pl1", "external_urls": {"spotify": "https://open.spotify.com/p"}}
        )
    )

    # Act
    playlist = await spotify.create_playlist("acc", "NY Playlist", "Songs")

    # Assert
    with check:
        assert playlist == Playlist("pl1", "https://open.spotify.com/p")
    with check:
        assert (seen[0].method, seen[0].url.path, json.loads(seen[0].content)) == (
            "POST",
            "/v1/me/playlists",
            {"name": "NY Playlist", "description": "Songs", "public": True},
        )


async def test_a_song_is_added_through_the_items_endpoint() -> None:
    # Arrange - /playlists/{id}/tracks was removed in Feb 2026
    spotify, seen = _spotify(lambda r: httpx2.Response(201, json={"snapshot_id": "s"}))

    # Act
    await spotify.add("acc", "pl1", f"spotify:track:{TRACK_ID}")

    # Assert
    assert (seen[0].method, seen[0].url.path, json.loads(seen[0].content)) == (
        "POST",
        "/v1/playlists/pl1/items",
        {"uris": [f"spotify:track:{TRACK_ID}"]},
    )


async def test_a_refusal_raises_with_where_and_status_only() -> None:
    spotify, _ = _spotify(lambda r: httpx2.Response(429, json={"error": "slow down"}))

    with pytest.raises(SpotifyError) as raised:
        await spotify.add("secret-access", "pl1", "spotify:track:x")

    assert (raised.value.where, raised.value.status, "secret-access" in str(raised.value)) == (
        "add",
        429,
        False,
    )


@pytest.mark.parametrize(("body", "user"), [({"id": "george1"}, "george1"), ({}, None)])
async def test_the_connected_account_is_read_from_me(body: Any, user: str | None) -> None:
    # Arrange
    spotify, seen = _spotify(lambda r: httpx2.Response(200, json=body))

    # Act
    account = await spotify.me("acc")

    # Assert
    assert (account, seen[0].url.path) == (user, "/v1/me")


@pytest.mark.parametrize(
    "error", [httpx2.ReadTimeout("slow"), httpx2.ConnectError("down")], ids=["timeout", "down"]
)
async def test_no_answer_from_spotify_is_a_spotify_error_with_status_0(error: Exception) -> None:
    """Review: httpx's own errors went past the friendly messages."""

    # Arrange
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise error

    spotify, _ = _spotify(handler)

    # Act + Assert - for the calls and for the token
    with pytest.raises(SpotifyError) as added:
        await spotify.add("acc", "pl1", "spotify:track:x")
    with pytest.raises(SpotifyError) as refreshed:
        await spotify.refresh("r")
    assert [(e.value.where, e.value.status) for e in (added, refreshed)] == [
        ("add", 0),
        ("refresh", 0),
    ]


def _track(name: str, artists: str) -> Track:
    return Track("x" * 22, name, artists)


GASOLINA = _track("Gasolina", "Daddy Yankee")
DESPACITO_ = _track("Despacito", "Luis Fonsi, Daddy Yankee")


@pytest.mark.parametrize(
    ("query", "tracks", "expected"),
    [
        # George, 2026-12-22: "add Despacito" added Gasolina (Spotify's first result)
        ("Despacito", [GASOLINA, DESPACITO_], DESPACITO_),
        ("despacito luis fonsi", [GASOLINA, DESPACITO_], DESPACITO_),
        # the version words in a title don't count against it
        (
            "fly me to the moon",
            [_track("Moon", "X"), _track("Fly Me To The Moon - 2008 Remastered", "Frank Sinatra")],
            _track("Fly Me To The Moon - 2008 Remastered", "Frank Sinatra"),
        ),
        # the artist breaks a tie between two equal titles
        (
            "hello adele",
            [_track("Hello", "Lionel Richie"), _track("Hello", "Adele")],
            _track("Hello", "Adele"),
        ),
        # nothing matches: Spotify's order
        ("zzz", [GASOLINA, DESPACITO_], GASOLINA),
        # Cyrillic titles
        (
            "кто пчелок уважает",
            [_track("Пчёлы", "X"), _track("Кто пчелок уважает", "Сыновья России")],
            _track("Кто пчелок уважает", "Сыновья России"),
        ),
    ],
    ids=["exact title", "title + artist", "remastered", "artist tie", "no match", "cyrillic"],
)
def test_the_best_match_is_by_title(query: str, tracks: list[Track], expected: Track) -> None:
    assert best_match(query, tracks) == expected


def test_no_tracks_is_no_match() -> None:
    assert best_match("x", []) is None


async def test_a_song_is_removed_through_the_items_endpoint() -> None:
    # Arrange - DELETE /playlists/{id}/tracks was removed in Feb 2026; the body is `items`
    spotify, seen = _spotify(lambda r: httpx2.Response(200, json={"snapshot_id": "s"}))

    # Act
    await spotify.remove("acc", "pl1", f"spotify:track:{TRACK_ID}")

    # Assert
    assert (seen[0].method, seen[0].url.path, json.loads(seen[0].content)) == (
        "DELETE",
        "/v1/playlists/pl1/items",
        {"items": [{"uri": f"spotify:track:{TRACK_ID}"}]},
    )


def test_a_strict_match_never_guesses() -> None:
    # Removing a song: "the closest" would take out the wrong one
    with check:
        assert best_match("bohemian rhapsody", [GASOLINA, DESPACITO_], strict=True) is None
    with check:
        assert best_match("daddy yankee", [GASOLINA], strict=True) == GASOLINA
    with check:
        assert best_match("", [GASOLINA], strict=True) is None


async def test_spotifys_reason_is_kept_cleaned_and_short() -> None:
    # Arrange - Spotify says why; the reason must stay plain (it goes to the log)
    body = {"error": {"status": 403, "message": "Insufficient client scope <script>" + "x" * 300}}
    spotify, _ = _spotify(lambda r: httpx2.Response(403, json=body))

    # Act
    with pytest.raises(SpotifyError) as raised:
        await spotify.search_tracks("acc", "x")

    # Assert
    reason = raised.value.reason
    assert reason.startswith("Insufficient client scope script") and len(reason) == 120


@pytest.mark.parametrize(("status", "exists"), [(200, True), (404, False)])
async def test_a_playlist_is_checked_with_a_get(status: int, exists: bool) -> None:
    # Arrange
    spotify, seen = _spotify(lambda r: httpx2.Response(status, json={"id": "pl1"}))

    # Act
    found = await spotify.playlist_exists("acc", "pl1")

    # Assert
    assert (found, seen[0].method, seen[0].url.path) == (exists, "GET", "/v1/playlists/pl1")


async def test_any_other_trouble_checking_a_playlist_raises() -> None:
    spotify, _ = _spotify(lambda r: httpx2.Response(502))

    with pytest.raises(SpotifyError):
        await spotify.playlist_exists("acc", "pl1")


async def test_spotifys_reason_is_kept_only_for_4xx() -> None:
    body = {"error": {"status": 500, "message": "Server trouble"}}
    spotify, _ = _spotify(lambda r: httpx2.Response(500, json=body))

    with pytest.raises(SpotifyError) as raised:
        await spotify.search_tracks("acc", "x")

    assert raised.value.reason == ""
