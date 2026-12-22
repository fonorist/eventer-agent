"""S1: the party playlist - the desk (Spotify faked), the tools through the real
eventer-mcp and agent loop, and connecting the host's account."""

import base64
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import anyio
import pytest
from pytest_check import check
from sqlalchemy import Engine
from sqlmodel import Session

from eventer_agent.agent.loop import Agent, Progress
from eventer_agent.agent.prompts import user_turn
from eventer_agent.crypto import TokenBox
from eventer_agent.db import SpotifyLink
from eventer_agent.gateway.mcp_client import McpGateway
from eventer_agent.music.connect import STATE_SECONDS, SpotifyConnect
from eventer_agent.music.desk import PROBLEMS, MusicDesk
from eventer_agent.music.spotify import Playlist, Spotify, SpotifyError, Tokens, Track
from eventer_agent.music.tools import MusicTools
from tests.fakes import NewUser, ScriptedClaude, calls, last_tool_results, says

pytestmark = pytest.mark.anyio

KEY = base64.urlsafe_b64encode(b"m" * 32).decode()
DESPACITO = Track("4uLU6hMCjMI75M1A2tKUQC", "Despacito", "Luis Fonsi")
OTHER = Track("7qiZfU4dY1lWllzX7mPBI3", "Shape of You", "Ed Sheeran")


@dataclass
class FakeSpotify:
    """Spotify for the desk: records what it was asked."""

    found: dict[str, Track | None] = field(default_factory=dict)  # query -> track
    refresh_token: str | None = None  # a NEW refresh token on refresh (rotation)
    fail: SpotifyError | None = None
    slow: float = 0.0
    playlists: list[str] = field(default_factory=list)
    added: list[tuple[str, str]] = field(default_factory=list)
    refreshes: list[str] = field(default_factory=list)
    removed: list[tuple[str, str]] = field(default_factory=list)
    account: str | None = "george"  # GET /me's id; None = Spotify doesn't say

    async def me(self, access: str) -> str | None:
        return self.account

    async def exchange(self, code: str, redirect_uri: str) -> Tokens:
        if code != "good-code":
            raise SpotifyError("exchange", 400)
        return Tokens("access-1", "refresh-1", 3600.0)

    async def refresh(self, refresh_token: str) -> Tokens:
        self.refreshes.append(refresh_token)
        return Tokens(f"access-{len(self.refreshes) + 1}", self.refresh_token, 3600.0)

    async def search_tracks(self, access: str, query: str) -> list[Track]:
        if self.fail:
            raise self.fail
        track = self.found.get(query, DESPACITO)
        return [] if track is None else [track]

    async def track(self, access: str, track_id: str) -> Track | None:
        return {DESPACITO.id: DESPACITO, OTHER.id: OTHER}.get(track_id)

    async def create_playlist(self, access: str, name: str, description: str) -> Playlist:
        await anyio.sleep(self.slow)
        self.playlists.append(name)
        return Playlist(
            f"pl{len(self.playlists)}", f"https://open.spotify.com/playlist/pl{len(self.playlists)}"
        )

    async def add(self, access: str, playlist_id: str, uri: str) -> None:
        self.added.append((playlist_id, uri))

    async def playlist_exists(self, access: str, playlist_id: str) -> bool:
        return True

    async def remove(self, access: str, playlist_id: str, uri: str) -> None:
        if self.fail:
            raise self.fail
        self.removed.append((playlist_id, uri))


@dataclass
class Clock:
    now: float = 1_000_000.0

    def __call__(self) -> float:
        return self.now


async def _no_fetch(url: str) -> str | None:
    return None


def _desk(engine: Engine, spotify: FakeSpotify, clock: Clock | None = None) -> MusicDesk:
    return MusicDesk(engine, TokenBox(KEY), spotify, _no_fetch, now=clock or Clock())  # type: ignore[arg-type]


async def _connected(engine: Engine, spotify: FakeSpotify, clock: Clock | None = None) -> MusicDesk:
    desk = _desk(engine, spotify, clock)
    await desk.connect("good-code", "https://bot/spotify/callback")
    return desk


# --- the desk ------------------------------------------------------------------------------


async def test_nothing_works_before_the_host_connects(agent_db: Engine) -> None:
    desk = _desk(agent_db, FakeSpotify())

    with check:
        assert await desk.add(event_id="evt_1", title="NY", song_text="Despacito") == {
            "error": PROBLEMS["not_connected"]
        }
    with check:  # reading the link needs no Spotify
        assert await desk.playlist(event_id="evt_1") == {"no_playlist": PROBLEMS["no_playlist"]}


async def test_the_refresh_token_is_kept_encrypted(agent_db: Engine) -> None:
    # Act
    await _connected(agent_db, FakeSpotify())

    # Assert
    with Session(agent_db) as session:
        link = session.get(SpotifyLink, 1)
    assert link is not None
    with check:
        assert "refresh-1" not in link.refresh_token_encrypted
    with check:
        assert TokenBox(KEY).unlock(link.refresh_token_encrypted) == "refresh-1"


async def test_the_first_song_makes_the_events_playlist_named_after_it(agent_db: Engine) -> None:
    # Arrange
    spotify = FakeSpotify()
    desk = await _connected(agent_db, spotify)

    # Act
    first = await desk.add(event_id="evt_1", title="New Year 2027", song_text="Despacito")
    second = await desk.add(
        event_id="evt_1", title="New Year 2027", song_text=f"spotify:track:{OTHER.id}"
    )

    # Assert - one playlist, both songs in it, said exactly
    with check:
        assert spotify.playlists == ["New Year 2027 Playlist"]
    with check:
        assert spotify.added == [("pl1", DESPACITO.uri), ("pl1", OTHER.uri)]
    with check:
        assert first == {
            "added": "Despacito – Luis Fonsi",
            "playlist_url": "https://open.spotify.com/playlist/pl1",
            "searched_for": "Despacito",
        }
    with check:
        assert second == {
            "added": "Shape of You – Ed Sheeran",
            "playlist_url": "https://open.spotify.com/playlist/pl1",
        }


async def test_each_event_has_its_own_playlist(agent_db: Engine) -> None:
    spotify = FakeSpotify()
    desk = await _connected(agent_db, spotify)

    await desk.add(event_id="evt_1", title="NY", song_text="Despacito")
    await desk.add(event_id="evt_2", title="Birthday", song_text="Despacito")

    assert (spotify.playlists, [p for p, _ in spotify.added]) == (
        ["NY Playlist", "Birthday Playlist"],
        ["pl1", "pl2"],
    )


async def test_the_same_song_isnt_added_twice(agent_db: Engine) -> None:
    spotify = FakeSpotify()
    desk = await _connected(agent_db, spotify)

    await desk.add(event_id="evt_1", title="NY", song_text="Despacito")
    again = await desk.add(event_id="evt_1", title="NY", song_text="despacito please")

    assert (again, len(spotify.added)) == (
        {
            "already_in_playlist": "Despacito – Luis Fonsi",
            "playlist_url": "https://open.spotify.com/playlist/pl1",
        },
        1,
    )


async def test_two_first_songs_at_once_make_one_playlist(agent_db: Engine) -> None:
    # Arrange - making the playlist takes a moment
    spotify = FakeSpotify(slow=0.1, found={"Shape of You": OTHER})
    desk = await _connected(agent_db, spotify)

    # Act
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(lambda: desk.add(event_id="evt_1", title="NY", song_text="Despacito"))
        tasks.start_soon(lambda: desk.add(event_id="evt_1", title="NY", song_text="Shape of You"))

    # Assert
    assert (spotify.playlists, len(spotify.added)) == (["NY Playlist"], 2)


async def test_nothing_found_says_what_was_searched(agent_db: Engine) -> None:
    spotify = FakeSpotify(found={"zzz qqq": None})
    desk = await _connected(agent_db, spotify)

    result = await desk.add(event_id="evt_1", title="NY", song_text="zzz qqq")

    assert (result, spotify.playlists) == (
        {"error": PROBLEMS["not_found"], "searched_for": "zzz qqq"},
        [],
    )


async def test_a_link_that_isnt_a_song_is_explained(agent_db: Engine) -> None:
    desk = await _connected(agent_db, FakeSpotify())

    result = await desk.add(
        event_id="evt_1",
        title="NY",
        song_text="https://open.spotify.com/album/1A2GTWGtFfWp7KSQTwWOyo",
    )

    assert result == {"error": PROBLEMS["not_a_song"]}


async def test_the_access_token_is_reused_then_refreshed_when_old(agent_db: Engine) -> None:
    # Arrange - Spotify rotates the refresh token on the refresh
    clock = Clock()
    spotify = FakeSpotify(refresh_token="refresh-2")
    desk = await _connected(agent_db, spotify, clock)

    # Act
    await desk.add(event_id="evt_1", title="NY", song_text="a")
    clock.now += 3600
    await desk.add(event_id="evt_1", title="NY", song_text="b")
    restarted = _desk(agent_db, spotify, clock)  # a new process: only the database is left
    await restarted.add(event_id="evt_1", title="NY", song_text="c")

    # Assert - no refresh while fresh; refreshed once old; the rotated token was kept, and
    # still knows whose account it is
    with check:
        assert spotify.refreshes == ["refresh-1", "refresh-2"]
    with Session(agent_db) as session:
        link = session.get(SpotifyLink, 1)
    assert link is not None and link.spotify_user_id == "george"


async def test_spotify_failing_is_said_plainly_and_a_refused_token_is_dropped(
    agent_db: Engine,
) -> None:
    # Arrange
    spotify = FakeSpotify(fail=SpotifyError("search", 401))
    desk = await _connected(agent_db, spotify)

    # Act
    result = await desk.add(event_id="evt_1", title="NY", song_text="Despacito")
    spotify.fail = None
    await desk.add(event_id="evt_1", title="NY", song_text="Despacito")

    # Assert - the next call refreshed instead of reusing the refused token
    assert (result, spotify.refreshes) == ({"error": PROBLEMS["spotify_down"]}, ["refresh-1"])


async def test_the_playlist_link_and_its_count(agent_db: Engine) -> None:
    spotify = FakeSpotify(found={"Shape of You": OTHER})
    desk = await _connected(agent_db, spotify)
    await desk.add(event_id="evt_1", title="NY", song_text="Despacito")
    await desk.add(event_id="evt_1", title="NY", song_text="Shape of You")

    assert await desk.playlist(event_id="evt_1") == {
        "playlist_url": "https://open.spotify.com/playlist/pl1",
        "songs_added": 2,
    }


# --- the tools, through the real eventer-mcp and agent loop ---------------------------------


async def _event(gateway: McpGateway, token: str, title: str = "New Year 2027") -> str:
    async with gateway.connect(token) as mcp:
        outcome = await mcp.call("create_event", {"title": title, "date": "2026-12-31"})
    return json.loads(outcome.text)["event"]["id"]


def _token_of(token: str | None) -> Any:
    async def owner_token() -> str | None:
        return token

    return owner_token


class Member:
    """An MCP session where get_event answers (a member of the event)."""

    async def call(self, name: str, arguments: dict[str, object]) -> Any:
        from eventer_agent.gateway.mcp_client import ToolOutcome

        return ToolOutcome('{"event": {"title": "NY"}}', False)


class FakeGateway:
    """Connects anyone as a member (the host check passes)."""

    def __init__(self) -> None:
        self.tokens: list[str] = []

    def connect(self, token: str) -> Any:
        from contextlib import asynccontextmanager

        self.tokens.append(token)

        @asynccontextmanager
        async def session() -> AsyncIterator[Member]:
            yield Member()

        return session()


def _turn(text: str) -> Any:
    from datetime import date

    return user_turn(name="George", today=date(2026, 12, 22), chat="private", text=text)


async def test_a_song_request_is_added_at_once_through_the_loop(
    agent_db: Engine, gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange
    george = await new_user("George")
    event_id = await _event(gateway, george)
    spotify = FakeSpotify()
    tools = MusicTools(await _connected(agent_db, spotify), gateway, _token_of(george))
    claude = ScriptedClaude(
        [calls("music_add", event_id=event_id, song="Despacito"), says("Added Despacito!")]
    )
    agent = Agent(claude, gateway, model="claude-test", local_tools=tools)
    progress = Progress()

    # Act
    reply = await agent.answer(
        token=george, history=[], turn=_turn("add Despacito"), progress=progress
    )

    # Assert - listed after eventer-mcp's tools; run at once (no Confirm); counted as a change
    names = [tool["name"] for tool in claude.requests[0]["tools"]]
    result = last_tool_results(claude.requests[1])[0]
    with check:
        assert names[-3:] == ["music_add", "music_remove", "music_playlist"]
    with check:
        assert (reply.text, progress.proposal, progress.changes) == (
            "Added Despacito!",
            None,
            ["music_add"],
        )
    with check:
        assert json.loads(result["content"])["added"] == "Despacito – Luis Fonsi"
    with check:
        assert spotify.playlists == ["New Year 2027 Playlist"]


async def test_someone_outside_the_event_adds_nothing(
    agent_db: Engine, gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange - Dana isn't in George's party
    george, dana = await new_user("George"), await new_user("Dana")
    event_id = await _event(gateway, george)
    spotify = FakeSpotify()
    tools = MusicTools(await _connected(agent_db, spotify), gateway, _token_of(george))

    # Act
    async with gateway.connect(dana) as mcp:
        outcome = await tools.call("music_add", {"event_id": event_id, "song": "Despacito"}, mcp)

    # Assert - the server's own refusal; Spotify never asked
    assert (outcome.is_error, spotify.added, spotify.playlists) == (True, [], [])


async def test_the_playlist_tool_gives_the_link(
    agent_db: Engine, gateway: McpGateway, new_user: NewUser
) -> None:
    george = await new_user("George")
    event_id = await _event(gateway, george, "Birthday")
    tools = MusicTools(await _connected(agent_db, FakeSpotify()), gateway, _token_of(george))

    async with gateway.connect(george) as mcp:
        before = await tools.call("music_playlist", {"event_id": event_id}, mcp)
        await tools.call("music_add", {"event_id": event_id, "song": "Despacito"}, mcp)
        after = await tools.call("music_playlist", {"event_id": event_id}, mcp)

    with check:
        assert (before.is_error, json.loads(before.text)) == (
            False,
            {"no_playlist": PROBLEMS["no_playlist"]},
        )
    with check:
        assert json.loads(after.text) == {
            "playlist_url": "https://open.spotify.com/playlist/pl1",
            "songs_added": 1,
        }


@pytest.mark.parametrize(
    ("name", "arguments", "says_"),
    [
        ("music_add", {"song": "x"}, "event_id is required."),
        ("music_add", {"event_id": "E", "song": " "}, "song is required."),
        ("music_other", {"event_id": "E"}, "Unknown tool music_other."),
    ],
    ids=["no event", "blank song", "unknown"],
)
async def test_bad_calls_are_errors_claude_can_fix(
    agent_db: Engine, name: str, arguments: dict[str, Any], says_: str
) -> None:
    tools = MusicTools(_desk(agent_db, FakeSpotify()), FakeGateway(), _token_of("host"))

    outcome = await tools.call(name, arguments, Member())

    assert (outcome.text, outcome.is_error) == (says_, True)


async def test_a_broken_desk_is_an_error_not_a_crash(agent_db: Engine) -> None:
    agent_db.dispose()
    with agent_db.begin() as connection:
        connection.exec_driver_sql("DROP TABLE spotifylink")
    tools = MusicTools(_desk(agent_db, FakeSpotify()), FakeGateway(), _token_of("host"))

    outcome = await tools.call("music_add", {"event_id": "E", "song": "Despacito"}, Member())

    assert outcome.is_error and "try again" in outcome.text


async def test_a_guests_own_event_gets_no_music(
    agent_db: Engine, gateway: McpGateway, new_user: NewUser
) -> None:
    """Review finding 1: otherwise any guest could create an event and fill the host's
    Spotify with public playlists named whatever they typed."""
    # Arrange - Dana makes her own party; George (the host, the bot's owner) isn't in it
    george, dana = await new_user("George"), await new_user("Dana")
    event_id = await _event(gateway, dana, "Dana's thing")
    spotify = FakeSpotify()
    tools = MusicTools(await _connected(agent_db, spotify), gateway, _token_of(george))

    # Act
    async with gateway.connect(dana) as mcp:
        added = await tools.call("music_add", {"event_id": event_id, "song": "Despacito"}, mcp)
        link = await tools.call("music_playlist", {"event_id": event_id}, mcp)

    # Assert - refused, and nothing in George's Spotify
    with check:
        assert (added.is_error, link.is_error) == (True, True)
    with check:
        assert "only for the host's own parties" in added.text
    with check:
        assert (spotify.playlists, spotify.added) == ([], [])


async def test_without_the_hosts_account_there_is_no_music(
    agent_db: Engine, gateway: McpGateway, new_user: NewUser
) -> None:
    # Arrange - the owner has no account here
    george = await new_user("George")
    event_id = await _event(gateway, george)
    spotify = FakeSpotify()
    tools = MusicTools(await _connected(agent_db, spotify), gateway, _token_of(None))

    # Act
    async with gateway.connect(george) as mcp:
        outcome = await tools.call("music_add", {"event_id": event_id, "song": "x"}, mcp)

    # Assert
    assert (outcome.is_error, spotify.added) == (True, [])


async def test_reading_the_playlist_link_is_no_change(
    agent_db: Engine, gateway: McpGateway, new_user: NewUser
) -> None:
    """Review finding 6: a 🎵 tap must not count as "the bot changed something"."""
    # Arrange
    george = await new_user("George")
    event_id = await _event(gateway, george)
    tools = MusicTools(await _connected(agent_db, FakeSpotify()), gateway, _token_of(george))
    claude = ScriptedClaude([calls("music_playlist", event_id=event_id), says("Here it is")])
    agent = Agent(claude, gateway, model="claude-test", local_tools=tools)
    progress = Progress()

    # Act
    await agent.answer(token=george, history=[], turn=_turn("🎵 Music"), progress=progress)

    # Assert
    assert (progress.tool_calls, progress.changes) == (["music_playlist"], [])


async def test_a_revoked_login_says_the_host_must_connect_again(agent_db: Engine) -> None:
    # Arrange - the access token is old; Spotify refuses the saved refresh token
    class Revoked(FakeSpotify):
        async def refresh(self, refresh_token: str) -> Tokens:
            raise SpotifyError("refresh", 400)

    clock = Clock()
    desk = MusicDesk(agent_db, TokenBox(KEY), Revoked(), _no_fetch, now=clock)  # type: ignore[arg-type]
    await desk.connect("good-code", "https://bot/spotify/callback")
    clock.now += 3600

    # Act
    result = await desk.add(event_id="evt_1", title="NY", song_text="Despacito")

    # Assert - not "try again in a minute" forever
    assert result == {"error": PROBLEMS["not_connected"]}


async def test_a_403_on_a_change_says_the_host_must_fix_spotify(agent_db: Engine) -> None:
    # Arrange - the search works, adding is refused
    class AddRefused(FakeSpotify):
        async def add(self, access: str, playlist_id: str, uri: str) -> None:
            raise SpotifyError("add", 403)

    desk = MusicDesk(agent_db, TokenBox(KEY), AddRefused(), _no_fetch, now=Clock())  # type: ignore[arg-type]
    await desk.connect("good-code", "https://bot/spotify/callback")

    # Act + Assert
    assert await desk.add(event_id="evt_1", title="NY", song_text="x") == {
        "error": PROBLEMS["spotify_refused"]
    }


async def test_a_refused_search_doesnt_blame_the_hosts_account(agent_db: Engine) -> None:
    """George's dev test: a 403 on the SEARCH said "the host may need Premium or
    /spotify" - his login was fine."""
    spotify = FakeSpotify(fail=SpotifyError("search", 403))
    desk = await _connected(agent_db, spotify)

    assert await desk.add(event_id="evt_1", title="NY", song_text="x") == {
        "error": PROBLEMS["search_refused"]
    }


async def test_connecting_another_account_starts_new_playlists(agent_db: Engine) -> None:
    """Another Spotify account couldn't change the old playlists."""
    # Arrange
    spotify = FakeSpotify()
    desk = await _connected(agent_db, spotify)
    await desk.add(event_id="evt_1", title="NY", song_text="Despacito")

    # Act
    spotify.account = "someone-else"
    await desk.connect("good-code", "https://bot/spotify/callback")
    again = await desk.add(event_id="evt_1", title="NY", song_text="Despacito")

    # Assert - a new playlist, and the song isn't "already in" it
    assert (spotify.playlists, again["playlist_url"]) == (
        ["NY Playlist", "NY Playlist"],
        "https://open.spotify.com/playlist/pl2",
    )


@pytest.mark.parametrize("account", ["george", None], ids=["same account", "spotify didn't say"])
async def test_connecting_again_keeps_the_playlists(agent_db: Engine, account: str | None) -> None:
    """Review A: the usual reason to reconnect is a revoked login - the guests' links must
    keep working, and the same song still isn't added twice."""
    # Arrange
    spotify = FakeSpotify()
    desk = await _connected(agent_db, spotify)
    await desk.add(event_id="evt_1", title="NY", song_text="Despacito")

    # Act
    spotify.account = account
    await desk.connect("good-code", "https://bot/spotify/callback")
    again = await desk.add(event_id="evt_1", title="NY", song_text="Despacito")

    # Assert
    with check:
        assert spotify.playlists == ["NY Playlist"]
    with check:
        assert again == {
            "already_in_playlist": "Despacito – Luis Fonsi",
            "playlist_url": "https://open.spotify.com/playlist/pl1",
        }
    with Session(agent_db) as session:
        link = session.get(SpotifyLink, 1)
    assert link is not None and link.spotify_user_id == "george"


async def test_a_failing_me_still_connects(agent_db: Engine) -> None:
    # Arrange - GET /me refused (an endpoint Spotify may limit)
    class NoMe(FakeSpotify):
        async def me(self, access: str) -> str | None:
            raise SpotifyError("me", 403)

    desk = MusicDesk(agent_db, TokenBox(KEY), NoMe(), _no_fetch, now=Clock())  # type: ignore[arg-type]

    # Act
    await desk.connect("good-code", "https://bot/spotify/callback")

    # Assert
    with Session(agent_db) as session:
        link = session.get(SpotifyLink, 1)
    assert link is not None and link.spotify_user_id is None


async def test_a_slow_spotify_is_given_up_on_in_time(
    agent_db: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    import eventer_agent.music.desk as desk_module

    # Arrange
    monkeypatch.setattr(desk_module, "MUSIC_SECONDS", 0.2)
    spotify = FakeSpotify(slow=30)
    desk = await _connected(agent_db, spotify)

    # Act
    with anyio.fail_after(5):
        result = await desk.add(event_id="evt_1", title="NY", song_text="Despacito")

    # Assert - review C: maybe mid-add, so never a plain "try again"
    assert result == {"error": PROBLEMS["spotify_slow"]}


async def test_one_events_first_song_doesnt_hold_up_another_event(agent_db: Engine) -> None:
    # Arrange - making evt_1's playlist takes a while
    spotify = FakeSpotify(slow=0.5)
    desk = await _connected(agent_db, spotify)
    await desk.add(event_id="evt_2", title="B", song_text="Despacito")  # evt_2 has one already
    spotify.slow = 0.5
    done: list[str] = []

    async def add(event_id: str) -> None:
        await desk.add(event_id=event_id, title="X", song_text="Shape of You")
        done.append(event_id)

    # Act
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(add, "evt_1")
        await anyio.sleep(0.05)
        tasks.start_soon(add, "evt_2")

    # Assert - evt_2 finished first: it never waited for evt_1's lock
    assert done == ["evt_2", "evt_1"]


async def test_nothing_of_the_hosts_own_answer_reaches_claude(agent_db: Engine) -> None:
    """Review D: the host check reads get_event with the OWNER's token - his balance and
    the like must never end up in the guest's tool result."""

    # Arrange - the owner's get_event carries something only he may see
    class OwnerSession:
        async def call(self, name: str, arguments: dict[str, object]) -> Any:
            from eventer_agent.gateway.mcp_client import ToolOutcome

            return ToolOutcome('{"event": {"title": "X"}, "my_balance": "OWNER-SECRET"}', False)

    class OwnerGateway:
        def connect(self, token: str) -> Any:
            from contextlib import asynccontextmanager

            @asynccontextmanager
            async def session() -> AsyncIterator[OwnerSession]:
                yield OwnerSession()

            return session()

    tools = MusicTools(await _connected(agent_db, FakeSpotify()), OwnerGateway(), _token_of("o"))

    # Act
    added = await tools.call("music_add", {"event_id": "E", "song": "Despacito"}, Member())
    link = await tools.call("music_playlist", {"event_id": "E"}, Member())

    # Assert
    assert "OWNER-SECRET" not in added.text + link.text


class _TimesOutOn:
    """The real Spotify client over a transport: tokens and search answer, `path` times out."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.seen: list[str] = []

    def http(self) -> Any:
        import httpx2

        def handler(request: httpx2.Request) -> httpx2.Response:
            self.seen.append(request.url.path)
            if request.url.path.endswith(self.path):
                raise httpx2.ReadTimeout("slow")
            if request.url.host == "accounts.spotify.com":
                return httpx2.Response(
                    200, json={"access_token": "a", "refresh_token": "r", "expires_in": 3600}
                )
            if request.url.path == "/v1/me":
                return httpx2.Response(200, json={"id": "george"})
            if request.url.path == "/v1/search":
                return httpx2.Response(
                    200,
                    json={
                        "tracks": {
                            "items": [
                                {
                                    "id": DESPACITO.id,
                                    "name": "Despacito",
                                    "artists": [{"name": "Luis Fonsi"}],
                                }
                            ]
                        }
                    },
                )
            return httpx2.Response(
                201, json={"id": "pl1", "external_urls": {"spotify": "https://p/pl1"}}
            )

        return httpx2.AsyncClient(transport=httpx2.MockTransport(handler))


@pytest.mark.parametrize(
    ("path", "problem"),
    [("/items", "spotify_slow"), ("/me/playlists", "spotify_slow"), ("/search", "spotify_down")],
    ids=["adding the song", "making the playlist", "searching"],
)
async def test_no_answer_from_spotify_says_whether_it_may_have_happened(
    agent_db: Engine, path: str, problem: str
) -> None:
    """Review: httpx's 10 s timeout fires before the desk's 25 s - on the add itself that's
    "it MAY be in the playlist", never "try again" (a second add would double it)."""
    # Arrange - the real client; only `path` gets no answer
    network = _TimesOutOn(path)
    spotify = Spotify("id", "secret", network.http)
    desk = MusicDesk(agent_db, TokenBox(KEY), spotify, _no_fetch, now=Clock())
    await desk.connect("code", "https://bot/spotify/callback")

    # Act
    result = await desk.add(event_id="evt_1", title="NY", song_text="Despacito")

    # Assert
    assert result == {"error": PROBLEMS[problem]}


async def test_no_answer_from_me_still_connects(agent_db: Engine) -> None:
    # Arrange
    network = _TimesOutOn("/v1/me")
    desk = MusicDesk(agent_db, TokenBox(KEY), Spotify("id", "secret", network.http), _no_fetch)

    # Act
    await desk.connect("code", "https://bot/spotify/callback")

    # Assert
    with Session(agent_db) as session:
        link = session.get(SpotifyLink, 1)
    assert link is not None and link.spotify_user_id is None


# --- connecting the host's Spotify ----------------------------------------------------------


def _connect(engine: Engine, clock: Clock, gateway: Any = None) -> SpotifyConnect:
    spotify = Spotify("client-id", "client-secret")
    desk = MusicDesk(engine, TokenBox(KEY), FakeSpotify(), _no_fetch, now=clock)  # type: ignore[arg-type]
    return SpotifyConnect(
        spotify, desk, "https://bot.example/", "client-secret", gateway=gateway, now=clock
    )


def _state(url: str) -> str:
    from urllib.parse import parse_qs, urlsplit

    return parse_qs(urlsplit(url).query)["state"][0]


async def test_the_link_the_bot_made_connects(agent_db: Engine) -> None:
    # Arrange
    clock = Clock()
    connect = _connect(agent_db, clock)

    # Act
    state = _state(connect.url())
    done = await connect.finish("good-code", state)

    # Assert
    with Session(agent_db) as session:
        assert (done, session.get(SpotifyLink, 1) is not None) == (True, True)
    assert connect.redirect_uri == "https://bot.example/spotify/callback"


@pytest.mark.parametrize(
    "how", ["tampered", "foreign", "old", "no state", "no code", "refused code"]
)
async def test_a_callback_the_bot_didnt_start_connects_nothing(agent_db: Engine, how: str) -> None:
    # Arrange
    clock = Clock()
    connect = _connect(agent_db, clock)
    state = _state(connect.url())
    code: str | None = "good-code"
    if how == "tampered":
        state = state[:-1] + ("0" if state[-1] != "0" else "1")
    elif how == "foreign":
        other = SpotifyConnect(Spotify("i", "s"), None, "https://x", "another-key", now=clock)  # type: ignore[arg-type]
        state = _state(other.url())
    elif how == "old":
        clock.now += STATE_SECONDS + 1
    elif how == "no state":
        state = ""
    elif how == "no code":
        code = None
    else:
        code = "bad-code"

    # Act
    done = await connect.finish(code, state)

    # Assert
    with Session(agent_db) as session:
        assert (done, session.get(SpotifyLink, 1)) == (False, None)


# --- /spotify ----------------------------------------------------------------------------


def _front(agent_db: Engine, admin: Any, gateway: McpGateway, connect: Any) -> Any:
    from tests.integration.test_join import _desk as join_desk

    return join_desk(agent_db, admin, gateway, spotify_connect=connect).front


async def test_only_the_host_gets_a_login_link(
    agent_db: Engine, admin: Any, gateway: McpGateway
) -> None:
    from eventer_agent.agent.texts import EN
    from tests.integration.test_join import DANA, OWNER, _owner_with_event, _visitor
    from tests.integration.test_join import _desk as join_desk

    # Arrange - George has a party
    connect = _connect(agent_db, Clock(), gateway)
    desk = join_desk(agent_db, admin, gateway, spotify_connect=connect)
    await _owner_with_event(desk, gateway)

    # Act
    dana = await desk.front.on_spotify(_visitor(DANA))
    george = await desk.front.on_spotify(_visitor(OWNER, "George"))

    # Assert
    with check:
        assert dana.text == EN.spotify_only_host
    with check:
        assert (george.text, george.link_button and george.link_button[0]) == (
            EN.spotify_connect,
            EN.spotify_button,
        )
    with check:  # a working login link, with George's chat in its signed state
        assert george.link_button and connect.asker_of(_state(george.link_button[1])) == (1, "en")


async def test_without_a_party_spotify_says_create_one_first(
    agent_db: Engine, admin: Any, gateway: McpGateway
) -> None:
    """George, 2026-12-22: /spotify gave a login link with no party to put music in."""
    from eventer_agent.agent.texts import EN
    from tests.integration.test_join import OWNER, _sign_up, _visitor
    from tests.integration.test_join import _desk as join_desk

    # Arrange - before George has an account, and with one but no event
    connect = _connect(agent_db, Clock(), gateway)
    desk = join_desk(agent_db, admin, gateway, spotify_connect=connect)
    before = await desk.front.on_spotify(_visitor(OWNER, "George"))
    await _sign_up(desk, OWNER, "George")

    # Act
    after = await desk.front.on_spotify(_visitor(OWNER, "George"))

    # Assert - no account yet: /start first (review 4); an account, no party: a party first
    assert (before.text, after.text) == (EN.spotify_no_account, EN.spotify_no_party)


async def test_once_connected_spotify_says_so(
    agent_db: Engine, admin: Any, gateway: McpGateway
) -> None:
    from eventer_agent.agent.texts import EN
    from tests.integration.test_join import OWNER, _owner_with_event, _visitor
    from tests.integration.test_join import _desk as join_desk

    # Arrange
    connect = _connect(agent_db, Clock(), gateway)
    desk = join_desk(agent_db, admin, gateway, spotify_connect=connect)
    await _owner_with_event(desk, gateway)
    await connect.finish("good-code", _state(connect.url()))

    # Act
    reply = await desk.front.on_spotify(_visitor(OWNER, "George"))

    # Assert - George, 2026-12-22: "I'll get message that I'm already connected and that
    # is all" - no link, no button
    assert (reply.text, reply.link_button) == (EN.spotify_already, None)


async def test_without_a_spotify_app_it_says_so(
    agent_db: Engine, admin: Any, gateway: McpGateway
) -> None:
    from eventer_agent.agent.texts import EN
    from tests.integration.test_join import OWNER, _visitor

    front = _front(agent_db, admin, gateway, None)

    assert (await front.on_spotify(_visitor(OWNER, "George"))).text == EN.spotify_not_set_up


def _local_connect(engine: Engine, clock: Clock, gateway: Any = None) -> SpotifyConnect:
    spotify = Spotify("client-id", "client-secret")
    desk = MusicDesk(engine, TokenBox(KEY), FakeSpotify(), _no_fetch, now=clock)  # type: ignore[arg-type]
    return SpotifyConnect(spotify, desk, None, "client-secret", gateway=gateway, now=clock)


async def test_the_local_bot_connects_with_the_pasted_address(
    agent_db: Engine, admin: Any, gateway: McpGateway
) -> None:
    """The dev bot has no public page: Spotify sends the host to 127.0.0.1, which doesn't
    load, and the host sends the bot that address."""
    from eventer_agent.agent.texts import EN
    from tests.integration.test_join import OWNER, _owner_with_event, _visitor
    from tests.integration.test_join import _desk as join_desk

    # Arrange - George has a party
    connect = _local_connect(agent_db, Clock(), gateway)
    desk = join_desk(agent_db, admin, gateway, spotify_connect=connect)
    await _owner_with_event(desk, gateway)
    front = desk.front
    george = _visitor(OWNER, "George")

    # Act
    asked = await front.on_spotify(george)
    state = _state(connect.url())
    address = f"http://127.0.0.1:8888/spotify/callback?code=good-code&state={state}"
    done = await front.on_spotify(george, address)

    # Assert
    with check:
        assert (asked.text, asked.link_button and asked.link_button[0]) == (
            EN.spotify_connect_local,
            EN.spotify_button,
        )
    with check:
        assert done.text == EN.spotify_connected
    with Session(agent_db) as session:
        assert session.get(SpotifyLink, 1) is not None


@pytest.mark.parametrize(
    "address",
    [
        "http://127.0.0.1:8888/spotify/callback?code=bad-code&state={state}",
        "https://evil.example/spotify/callback?code=good-code&state={state}",
        "http://127.0.0.1:8888/spotify/callback?code=good-code&state=1.forged",
        "just some words",
    ],
    ids=["refused code", "other address", "forged state", "not an address"],
)
async def test_a_wrong_pasted_address_connects_nothing(
    agent_db: Engine, admin: Any, gateway: McpGateway, address: str
) -> None:
    from eventer_agent.agent.texts import EN
    from tests.integration.test_join import OWNER, _visitor

    connect = _local_connect(agent_db, Clock())
    front = _front(agent_db, admin, gateway, connect)
    pasted = address.format(state=_state(connect.url()))

    reply = await front.on_spotify(_visitor(OWNER, "George"), pasted)

    with check:
        assert reply.text == EN.spotify_not_connected
    with Session(agent_db) as session:
        assert session.get(SpotifyLink, 1) is None


async def test_a_guest_cant_paste_an_address_either(
    agent_db: Engine, admin: Any, gateway: McpGateway
) -> None:
    from eventer_agent.agent.texts import EN
    from tests.integration.test_join import DANA, _visitor

    connect = _local_connect(agent_db, Clock())
    front = _front(agent_db, admin, gateway, connect)
    address = f"http://127.0.0.1:8888/spotify/callback?code=good-code&state={_state(connect.url())}"

    reply = await front.on_spotify(_visitor(DANA), address)

    with Session(agent_db) as session:
        assert (reply.text, session.get(SpotifyLink, 1)) == (EN.spotify_only_host, None)


@pytest.mark.parametrize(
    "message",
    [
        "{address}",
        "here it is: {address} ",
    ],
    ids=["just the address", "in a sentence"],
)
async def test_the_pasted_address_without_the_command_connects_and_never_reaches_claude(
    agent_db: Engine, admin: Any, gateway: McpGateway, message: str
) -> None:
    """George pasted it without /spotify: it went to Claude (and the history)."""
    from eventer_agent.agent.texts import EN
    from tests.integration.test_join import OWNER, _visitor
    from tests.integration.test_join import _desk as join_desk

    # Arrange - the owner has an account; Claude would fail if asked (no script)
    connect = _local_connect(agent_db, Clock(), gateway)
    desk = join_desk(agent_db, admin, gateway, spotify_connect=connect)
    george = _visitor(OWNER, "George")
    await desk.front.on_start(george, None)
    await desk.front.on_text(george, "George")
    address = f"http://127.0.0.1:8888/spotify/callback?code=good-code&state={_state(connect.url())}"

    # Act
    reply = await desk.front.on_text(george, message.format(address=address))

    # Assert
    with check:
        assert reply.text == EN.spotify_connected
    with check:
        assert desk.claude.requests == []
    with check:
        assert "good-code" not in json.dumps(await desk.history.messages(OWNER))


@pytest.mark.parametrize(
    ("where", "status", "problem"),
    [("add", 503, "spotify_slow"), ("search", 503, "spotify_down"), ("add", 429, "spotify_down")],
    ids=["gateway error on the add", "on a read", "rate limit on the add"],
)
async def test_a_server_error_on_the_add_may_have_happened(
    agent_db: Engine, where: str, status: int, problem: str
) -> None:
    # Arrange
    class Fails(FakeSpotify):
        async def add(self, access: str, playlist_id: str, uri: str) -> None:
            if where == "add":
                raise SpotifyError("add", status)

        async def search_tracks(self, access: str, query: str) -> list[Track]:
            if where == "search":
                raise SpotifyError("search", status)
            return [DESPACITO]

    desk = MusicDesk(agent_db, TokenBox(KEY), Fails(), _no_fetch, now=Clock())  # type: ignore[arg-type]
    await desk.connect("good-code", "https://bot/spotify/callback")

    # Act
    result = await desk.add(event_id="evt_1", title="NY", song_text="Despacito")

    # Assert
    assert result == {"error": PROBLEMS[problem]}


async def test_spotify_again_offers_the_button_even_when_connected(
    agent_db: Engine, admin: Any, gateway: McpGateway
) -> None:
    """To connect ANOTHER account: /spotify again (not in the menu)."""
    from eventer_agent.agent.texts import EN
    from tests.integration.test_join import OWNER, _owner_with_event, _visitor
    from tests.integration.test_join import _desk as join_desk

    # Arrange
    connect = _connect(agent_db, Clock(), gateway)
    desk = join_desk(agent_db, admin, gateway, spotify_connect=connect)
    await _owner_with_event(desk, gateway)
    await connect.finish("good-code", _state(connect.url()))

    # Act
    reply = await desk.front.on_spotify(_visitor(OWNER, "George"), "again")

    # Assert
    assert (reply.text, reply.link_button and reply.link_button[0]) == (
        EN.spotify_connect,
        EN.spotify_button,
    )


async def test_the_host_hears_in_telegram_when_the_login_lands(agent_db: Engine) -> None:
    """The page connects; the bot writes "connected" in his chat by itself."""
    # Arrange - George asked from chat 7, in Russian
    told: list[tuple[int, str]] = []

    async def notify(chat_id: int, lang: str) -> None:
        told.append((chat_id, lang))

    connect = _connect(agent_db, Clock())
    connect.tell_with(notify)  # type: ignore[arg-type]
    state = _state(connect.url((7, "ru")))

    # Act - the page (Spotify's redirect), then a pasted address on the local bot
    page = await connect.finish("good-code", state)

    # Assert
    assert (page, told) == (True, [(7, "ru")])


async def test_a_pasted_address_isnt_told_twice(agent_db: Engine) -> None:
    # Arrange
    told: list[tuple[int, str]] = []

    async def notify(chat_id: int, lang: str) -> None:
        told.append((chat_id, lang))

    connect = _local_connect(agent_db, Clock())
    connect.tell_with(notify)  # type: ignore[arg-type]
    state = _state(connect.url((7, "en")))

    # Act - the reply to the paste itself says "connected"
    done = await connect.finish_pasted(
        f"http://127.0.0.1:8888/spotify/callback?code=good-code&state={state}"
    )

    # Assert
    assert (done, told) == (True, [])


async def test_a_failing_telegram_message_still_connects(agent_db: Engine) -> None:
    async def notify(chat_id: int, lang: str) -> None:
        raise RuntimeError("telegram down")

    connect = _connect(agent_db, Clock())
    connect.tell_with(notify)  # type: ignore[arg-type]

    assert await connect.finish("good-code", _state(connect.url((7, "en")))) is True


# --- removing songs (George, 2026-12-22: guests their own, the host any) ------------------

GASOLINA = Track("2RcbwKhRnBdpGOAGzbqFvW", "Gasolina", "Daddy Yankee")
DANA, MAX, GEORGE_ID, NOBODY = 202, 303, 101, 404
PERFECT = Track("0tgVpDi06FyKpA1z0VMD4v", "Perfect", "Ed Sheeran")


async def _with_songs(agent_db: Engine) -> tuple[MusicDesk, FakeSpotify]:
    """Dana added Gasolina, then Despacito; Max added Shape of You."""
    spotify = FakeSpotify(found={"Gasolina": GASOLINA, "Shape of You": OTHER})
    desk = await _connected(agent_db, spotify)
    for song, who in (("Gasolina", DANA), ("Despacito", DANA), ("Shape of You", MAX)):
        await desk.add(event_id="evt_1", title="NY", song_text=song, added_by=who)
    return desk, spotify


async def test_a_guest_removes_their_last_song(agent_db: Engine) -> None:
    # Arrange
    desk, spotify = await _with_songs(agent_db)

    # Act - "remove the last song I added": no name
    result = await desk.remove(event_id="evt_1", song_text="", removed_by=DANA, is_host=False)

    # Assert - Despacito (her LAST one), out of Spotify and out of the notes
    with check:
        assert result == {
            "removed": "Despacito – Luis Fonsi",
            "playlist_url": "https://open.spotify.com/playlist/pl1",
        }
    with check:
        assert spotify.removed == [("pl1", DESPACITO.uri)]
    with check:
        assert (await desk.playlist(event_id="evt_1"))["songs_added"] == 2


async def test_a_guest_removes_their_song_by_name_and_can_add_it_again(agent_db: Engine) -> None:
    # Arrange
    desk, spotify = await _with_songs(agent_db)

    # Act
    removed = await desk.remove(
        event_id="evt_1", song_text="gasolina", removed_by=DANA, is_host=False
    )
    again = await desk.add(event_id="evt_1", title="NY", song_text="Gasolina", added_by=DANA)

    # Assert
    with check:
        assert removed["removed"] == "Gasolina – Daddy Yankee"
    with check:
        assert again["added"] == "Gasolina – Daddy Yankee"


async def test_a_guest_cant_remove_someone_elses_song(agent_db: Engine) -> None:
    desk, spotify = await _with_songs(agent_db)

    result = await desk.remove(
        event_id="evt_1", song_text="Shape of You", removed_by=DANA, is_host=False
    )

    assert (result, spotify.removed) == ({"error": PROBLEMS["not_theirs"]}, [])


async def test_the_host_removes_any_song(agent_db: Engine) -> None:
    desk, spotify = await _with_songs(agent_db)

    result = await desk.remove(
        event_id="evt_1", song_text="ed sheeran", removed_by=GEORGE_ID, is_host=True
    )

    assert (result["removed"], spotify.removed) == (
        "Shape of You – Ed Sheeran",
        [("pl1", OTHER.uri)],
    )


@pytest.mark.parametrize(
    ("song", "who", "problem"),
    [
        ("Bohemian Rhapsody", DANA, "no_such_song"),  # never added: never "the closest"
        ("", NOBODY, "nothing_to_remove"),
        ("Gasolina", NOBODY, "not_theirs"),
        ("shape", MAX, "no_such_song"),  # review: a loose word ("love") removed Love Story
        ("the song", DANA, "no_such_song"),  # review: "the" removed Hey Jude
        ("despa", DANA, "no_such_song"),
    ],
    ids=[
        "not added",
        "no songs of theirs",
        "named, but not theirs",
        "one word of a title",
        "filler words only",
        "part of a word",
    ],
)
async def test_nothing_is_removed_by_a_guess(
    agent_db: Engine, song: str, who: int, problem: str
) -> None:
    desk, spotify = await _with_songs(agent_db)

    result = await desk.remove(event_id="evt_1", song_text=song, removed_by=who, is_host=False)

    assert (result, spotify.removed) == ({"error": PROBLEMS[problem]}, [])


async def test_no_answer_to_a_removal_may_have_happened(agent_db: Engine) -> None:
    # Arrange
    desk, spotify = await _with_songs(agent_db)
    spotify.fail = SpotifyError("remove", 0)

    # Act
    result = await desk.remove(event_id="evt_1", song_text="", removed_by=DANA, is_host=False)

    # Assert - "it MAY be gone", and still noted as there (nothing known for sure)
    with check:
        assert result == {"error": PROBLEMS["spotify_slow_remove"]}
    with check:
        assert (await desk.playlist(event_id="evt_1"))["songs_added"] == 3


async def test_the_loop_remembers_who_added_a_song_and_only_lets_them_remove_it(
    agent_db: Engine, gateway: McpGateway, new_user: NewUser
) -> None:
    """Through the real loop and eventer-mcp: the sender is their Telegram id (review: no
    token, not even hashed, reaches the bot's own tools)."""
    # Arrange - George's party; Dana is a guest
    george, dana = await new_user("George"), await new_user("Dana")
    event_id = await _event(gateway, george)
    async with gateway.connect(george) as mcp:
        code = json.loads((await mcp.call("create_invite", {"event_id": event_id})).text)["code"]
    async with gateway.connect(dana) as mcp:
        await mcp.call("join_event", {"invite_code": code})
    spotify = FakeSpotify()
    tools = MusicTools(await _connected(agent_db, spotify), gateway, _token_of(george))

    async def answer(token: str, sender: int, *steps: Any) -> Any:
        claude = ScriptedClaude([*steps, says("ok")])
        agent = Agent(claude, gateway, model="claude-test", local_tools=tools)
        progress = Progress()
        await agent.answer(
            token=token, history=[], turn=_turn("x"), progress=progress, sender=sender
        )
        return json.loads(last_tool_results(claude.requests[-1])[0]["content"])

    # Act - Dana adds; George (not the adder, but the event's HOST) removes it
    await answer(dana, 202, calls("music_add", event_id=event_id, song="Despacito"))
    with Session(agent_db) as session:
        from eventer_agent.db import EventTrack

        noted = session.get(EventTrack, (event_id, DESPACITO.id))
    mine = await answer(george, 101, calls("music_remove", event_id=event_id))
    removed = await answer(george, 101, calls("music_remove", event_id=event_id, song="despacito"))

    # Assert - her Telegram id; "my last song" is the host's OWN (he has none); by name
    # the host could take hers out
    assert noted is not None
    with check:
        assert noted.added_by == 202
    with check:
        assert mine == {"error": PROBLEMS["nothing_to_remove"]}
    with check:
        assert noted.label == "Despacito – Luis Fonsi"
    with check:
        assert removed == {
            "removed": "Despacito – Luis Fonsi",
            "playlist_url": "https://open.spotify.com/playlist/pl1",
        }


async def test_after_a_revoked_login_spotify_offers_the_button_again(
    agent_db: Engine, admin: Any, gateway: McpGateway
) -> None:
    """Review: a refused login said "already connected" while guests heard "the host
    needs to send /spotify" - a dead end."""
    from eventer_agent.agent.texts import EN
    from tests.integration.test_join import OWNER, _owner_with_event, _visitor
    from tests.integration.test_join import _desk as join_desk

    # Arrange - connected; then Spotify refuses the saved login (once the access is old)
    class Revoked(FakeSpotify):
        async def refresh(self, refresh_token: str) -> Tokens:
            raise SpotifyError("refresh", 400)

    clock = Clock()
    music = MusicDesk(agent_db, TokenBox(KEY), Revoked(), _no_fetch, now=clock)  # type: ignore[arg-type]
    connect = SpotifyConnect(
        Spotify("i", "s"), music, "https://bot.example/", "s", gateway=gateway, now=clock
    )
    desk = join_desk(agent_db, admin, gateway, spotify_connect=connect)
    await _owner_with_event(desk, gateway)
    await connect.finish("good-code", _state(connect.url()))
    clock.now += 3600
    refused = await music.add(event_id="evt_1", title="NY", song_text="Despacito")

    # Act - /spotify; then the new login lands
    reply = await desk.front.on_spotify(_visitor(OWNER, "George"))
    assert reply.link_button is not None
    await connect.finish("good-code", _state(reply.link_button[1]))
    after = await desk.front.on_spotify(_visitor(OWNER, "George"))

    # Assert - the button, not "already connected"; connected again clears the mark
    with check:
        assert refused == {"error": PROBLEMS["not_connected"]}
    with check:
        assert reply.text == EN.spotify_connect
    with check:
        assert after.text == EN.spotify_already


async def test_the_asker_survives_a_restart(agent_db: Engine) -> None:
    """Who asked travels in the signed state: a new process can still tell him."""
    # Arrange - the link made by one process, the callback answered by another
    told: list[tuple[int, str]] = []

    async def notify(chat_id: int, lang: str) -> None:
        told.append((chat_id, lang))

    first = _connect(agent_db, Clock())
    state = _state(first.url((7, "he")))
    restarted = _connect(agent_db, Clock())
    restarted.tell_with(notify)  # type: ignore[arg-type]

    # Act
    done = await restarted.finish("good-code", state)

    # Assert
    assert (done, told) == (True, [(7, "he")])


@pytest.mark.parametrize("change", ["chat", "lang"], ids=["another chat", "another language"])
async def test_a_changed_asker_in_the_state_is_refused(agent_db: Engine, change: str) -> None:
    connect = _connect(agent_db, Clock())
    stamp, chat, lang, signature = _state(connect.url((7, "en"))).split(".")
    forged = (
        f"{stamp}.8.{lang}.{signature}" if change == "chat" else f"{stamp}.{chat}.ru.{signature}"
    )

    assert await connect.finish("good-code", forged) is False


class PlaylistDeleted(FakeSpotify):
    """pl1 was deleted in Spotify by the host: adding to or removing from it is a 404."""

    async def add(self, access: str, playlist_id: str, uri: str) -> None:
        if playlist_id == "pl1" and self.playlists_deleted:
            raise SpotifyError("add", 404, "Resource not found")
        await super().add(access, playlist_id, uri)

    async def remove(self, access: str, playlist_id: str, uri: str) -> None:
        if playlist_id == "pl1" and self.playlists_deleted:
            raise SpotifyError("remove", 404, "Resource not found")
        await super().remove(access, playlist_id, uri)

    async def playlist_exists(self, access: str, playlist_id: str) -> bool:
        return not (playlist_id == "pl1" and self.playlists_deleted)

    playlists_deleted: bool = False


async def test_a_playlist_deleted_in_spotify_is_made_again_on_the_next_song(
    agent_db: Engine,
) -> None:
    """George deleted the playlist in Spotify: every add said "try again" (404)."""
    # Arrange
    spotify = PlaylistDeleted(found={"Shape of You": OTHER})
    desk = await _connected(agent_db, spotify)
    await desk.add(event_id="evt_1", title="NY", song_text="Despacito")
    spotify.playlists_deleted = True

    # Act
    again = await desk.add(event_id="evt_1", title="NY", song_text="Shape of You")
    link = await desk.playlist(event_id="evt_1")

    # Assert - a new playlist with the same name; the song in it; the old songs forgotten
    with check:
        assert spotify.playlists == ["NY Playlist", "NY Playlist"]
    with check:
        assert again == {
            "added": "Shape of You – Ed Sheeran",
            "playlist_url": "https://open.spotify.com/playlist/pl2",
            "searched_for": "Shape of You",
        }
    with check:
        assert link == {"playlist_url": "https://open.spotify.com/playlist/pl2", "songs_added": 1}


async def test_removing_from_a_deleted_playlist_says_so(agent_db: Engine) -> None:
    # Arrange
    spotify = PlaylistDeleted()
    desk = await _connected(agent_db, spotify)
    await desk.add(event_id="evt_1", title="NY", song_text="Despacito", added_by=DANA)
    spotify.playlists_deleted = True

    # Act
    result = await desk.remove(event_id="evt_1", song_text="", removed_by=DANA, is_host=False)

    # Assert - said plainly; the bot forgot the gone playlist
    with check:
        assert result == {"error": PROBLEMS["playlist_gone"]}
    with check:
        assert await desk.playlist(event_id="evt_1") == {"no_playlist": PROBLEMS["no_playlist"]}


async def test_the_hosts_last_song_is_his_own(agent_db: Engine) -> None:
    """Review: for the host, "my last song" removed anyone's newest song."""
    # Arrange - Dana's and Max's songs, then the host's Perfect
    desk, spotify = await _with_songs(agent_db)
    spotify.found["Perfect"] = PERFECT
    await desk.add(event_id="evt_1", title="NY", song_text="Perfect", added_by=GEORGE_ID)
    spotify.found["Hey Jude"] = Track("0aym2LBJBk9DAYuHHutrIl", "Hey Jude", "The Beatles")
    await desk.add(event_id="evt_1", title="NY", song_text="Hey Jude", added_by=MAX)

    # Act - the host; a guest's song is the newest
    result = await desk.remove(event_id="evt_1", song_text="", removed_by=GEORGE_ID, is_host=True)

    # Assert
    assert (result.get("removed"), spotify.removed) == (
        "Perfect – Ed Sheeran",
        [("pl1", PERFECT.uri)],
    )


async def test_two_songs_by_one_name_ask_which(agent_db: Engine) -> None:
    # Arrange - two Ed Sheeran songs
    spotify = FakeSpotify(found={"Shape of You": OTHER, "Perfect": PERFECT})
    desk = await _connected(agent_db, spotify)
    for song in ("Shape of You", "Perfect"):
        await desk.add(event_id="evt_1", title="NY", song_text=song, added_by=DANA)

    # Act
    result = await desk.remove(
        event_id="evt_1", song_text="ed sheeran", removed_by=DANA, is_host=False
    )

    # Assert - nothing removed; Claude gets both to ask
    assert (result, spotify.removed) == (
        {
            "error": PROBLEMS["which_one"],
            "candidates": ["Shape of You – Ed Sheeran", "Perfect – Ed Sheeran"],
        },
        [],
    )


@pytest.mark.parametrize("act", ["add", "remove"])
async def test_a_404_from_a_playlist_that_still_exists_forgets_nothing(
    agent_db: Engine, act: str
) -> None:
    """Review: a 404 from a changed endpoint must not erase who added what. Only when
    Spotify confirms the playlist is gone (GET 404 too) is it forgotten."""
    # Arrange - every add/remove to pl1 is a 404, but the playlist is still there
    spotify = PlaylistDeleted(found={"Shape of You": OTHER})
    desk = await _connected(agent_db, spotify)
    await desk.add(event_id="evt_1", title="NY", song_text="Despacito", added_by=DANA)
    spotify.playlists_deleted = True
    spotify.playlist_exists = _exists  # type: ignore[method-assign]

    # Act
    if act == "add":
        result = await desk.add(event_id="evt_1", title="NY", song_text="Shape of You")
    else:
        result = await desk.remove(event_id="evt_1", song_text="", removed_by=DANA, is_host=False)

    # Assert - its own message (not "try again": it won't pass by itself); no new
    # playlist; the notes kept
    with check:
        assert result == {"error": PROBLEMS["playlist_stuck"]}
    with check:
        assert spotify.playlists == ["NY Playlist"]
    with check:
        assert await desk.playlist(event_id="evt_1") == {
            "playlist_url": "https://open.spotify.com/playlist/pl1",
            "songs_added": 1,
        }


async def _exists(access: str, playlist_id: str) -> bool:
    return True


async def test_a_name_of_filler_words_only_never_matches(agent_db: Engine) -> None:
    """Review: with "Infinity – The The" in the playlist, "remove the hey jude" (not there)
    removed Infinity at once. "Tyler, The Creator" stays a real name (Tyler, Creator)."""
    # Arrange
    spotify = FakeSpotify(
        found={
            "Infinity": Track("1" * 22, "Infinity", "The The"),
            "Earfquake": Track("2" * 22, "Earfquake", "Tyler, The Creator"),
            "My Song": Track("5" * 22, "My Song", "Labi Siffre"),
        }
    )
    desk = await _connected(agent_db, spotify)
    for song in ("Infinity", "Earfquake", "My Song"):
        await desk.add(event_id="evt_1", title="NY", song_text=song, added_by=DANA)

    # Act
    results = [
        await desk.remove(event_id="evt_1", song_text=text, removed_by=DANA, is_host=False)
        for text in ("the hey jude", "the despacito", "my song despacito")
    ]

    # Assert
    assert (results, spotify.removed) == ([{"error": PROBLEMS["no_such_song"]}] * 3, [])


async def test_a_guest_is_offered_only_their_own_songs(agent_db: Engine) -> None:
    # Arrange - Dana added Shape of You, Max added Perfect: both Ed Sheeran
    spotify = FakeSpotify(found={"Shape of You": OTHER, "Perfect": PERFECT})
    desk = await _connected(agent_db, spotify)
    await desk.add(event_id="evt_1", title="NY", song_text="Shape of You", added_by=DANA)
    await desk.add(event_id="evt_1", title="NY", song_text="Perfect", added_by=MAX)

    # Act - Dana can only take out hers: no question
    result = await desk.remove(
        event_id="evt_1", song_text="ed sheeran", removed_by=DANA, is_host=False
    )

    # Assert
    assert (result.get("removed"), spotify.removed) == (
        "Shape of You – Ed Sheeran",
        [("pl1", OTHER.uri)],
    )


async def test_a_whole_title_beats_a_shorter_one(agent_db: Engine) -> None:
    # Arrange - "Love" and "Love Story" both in the playlist
    love = Track("3" * 22, "Love", "Kendrick Lamar")
    story = Track("4" * 22, "Love Story", "Taylor Swift")
    spotify = FakeSpotify(found={"Love": love, "Love Story": story})
    desk = await _connected(agent_db, spotify)
    for song in ("Love", "Love Story"):
        await desk.add(event_id="evt_1", title="NY", song_text=song, added_by=DANA)

    # Act
    result = await desk.remove(
        event_id="evt_1", song_text="remove love story", removed_by=DANA, is_host=False
    )

    # Assert
    assert (result.get("removed"), spotify.removed) == (
        "Love Story – Taylor Swift",
        [("pl1", story.uri)],
    )


@pytest.mark.parametrize("song", ["", "Gasolina"], ids=["the last one", "by name"])
async def test_no_sender_removes_nothing(agent_db: Engine, song: str) -> None:
    """Review: with no sender, songs of people who used /forget (NULL) counted as "theirs"."""
    # Arrange - Gasolina's adder used /forget
    desk, spotify = await _with_songs(agent_db)
    with Session(agent_db) as session:
        from eventer_agent.db import EventTrack

        row = session.get(EventTrack, ("evt_1", GASOLINA.id))
        assert row is not None
        row.added_by = None
        session.add(row)
        session.commit()

    # Act
    result = await desk.remove(event_id="evt_1", song_text=song, removed_by=None, is_host=False)

    # Assert
    assert (result, spotify.removed) == ({"error": PROBLEMS["nothing_to_remove"]}, [])
