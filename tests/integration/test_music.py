"""S1: the party playlist - the desk (Spotify faked), the tools through the real
eventer-mcp and agent loop, and connecting the host's account."""

import base64
import json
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

    async def exchange(self, code: str, redirect_uri: str) -> Tokens:
        if code != "good-code":
            raise SpotifyError("exchange", 400)
        return Tokens("access-1", "refresh-1", 3600.0)

    async def refresh(self, refresh_token: str) -> Tokens:
        self.refreshes.append(refresh_token)
        return Tokens(f"access-{len(self.refreshes) + 1}", self.refresh_token, 3600.0)

    async def search_track(self, access: str, query: str) -> Track | None:
        if self.fail:
            raise self.fail
        return self.found.get(query, DESPACITO)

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
    with check:
        assert await desk.playlist(event_id="evt_1", title="NY") == {
            "error": PROBLEMS["not_connected"]
        }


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
    await restarted.playlist(event_id="evt_1", title="NY")

    # Assert - no refresh while fresh; refreshed once old; the rotated token was kept
    assert spotify.refreshes == ["refresh-1", "refresh-2"]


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

    assert await desk.playlist(event_id="evt_1", title="NY") == {
        "playlist_url": "https://open.spotify.com/playlist/pl1",
        "songs_added": 2,
    }


# --- the tools, through the real eventer-mcp and agent loop ---------------------------------


async def _event(gateway: McpGateway, token: str, title: str = "New Year 2027") -> str:
    async with gateway.connect(token) as mcp:
        outcome = await mcp.call("create_event", {"title": title, "date": "2026-12-31"})
    return json.loads(outcome.text)["event"]["id"]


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
    tools = MusicTools(await _connected(agent_db, spotify))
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
        assert names[-2:] == ["music_add", "music_playlist"]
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
    tools = MusicTools(await _connected(agent_db, spotify))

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
    tools = MusicTools(await _connected(agent_db, FakeSpotify()))

    async with gateway.connect(george) as mcp:
        outcome = await tools.call("music_playlist", {"event_id": event_id}, mcp)

    assert (outcome.is_error, json.loads(outcome.text)) == (
        False,
        {"playlist_url": "https://open.spotify.com/playlist/pl1", "songs_added": 0},
    )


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
    class Member:
        async def call(self, name: str, arguments: dict[str, object]) -> Any:
            from eventer_agent.gateway.mcp_client import ToolOutcome

            return ToolOutcome('{"event": {"title": "NY"}}', False)

    tools = MusicTools(_desk(agent_db, FakeSpotify()))

    outcome = await tools.call(name, arguments, Member())

    assert (outcome.text, outcome.is_error) == (says_, True)


async def test_a_broken_desk_is_an_error_not_a_crash(agent_db: Engine) -> None:
    class Member:
        async def call(self, name: str, arguments: dict[str, object]) -> Any:
            from eventer_agent.gateway.mcp_client import ToolOutcome

            return ToolOutcome('{"event": {"title": "NY"}}', False)

    agent_db.dispose()
    with agent_db.begin() as connection:
        connection.exec_driver_sql("DROP TABLE spotifylink")
    tools = MusicTools(_desk(agent_db, FakeSpotify()))

    outcome = await tools.call("music_add", {"event_id": "E", "song": "Despacito"}, Member())

    assert outcome.is_error and "try again" in outcome.text


# --- connecting the host's Spotify ----------------------------------------------------------


def _connect(engine: Engine, clock: Clock) -> SpotifyConnect:
    spotify = Spotify("client-id", "client-secret")
    desk = MusicDesk(engine, TokenBox(KEY), FakeSpotify(), _no_fetch, now=clock)  # type: ignore[arg-type]
    return SpotifyConnect(spotify, desk, "https://bot.example/", "client-secret", now=clock)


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


# --- /spotify and the callback page ---------------------------------------------------------


@pytest.mark.parametrize(
    ("who", "music", "connect", "expected"),
    [
        ("guest", True, True, "spotify_only_host"),
        ("owner", False, False, "spotify_not_set_up"),
        ("owner", True, False, "spotify_hosted_only"),
    ],
    ids=["a guest", "no spotify app", "local bot"],
)
async def test_only_the_host_gets_the_login_link_and_only_when_it_can_work(
    agent_db: Engine,
    admin: Any,
    gateway: McpGateway,
    who: str,
    music: bool,
    connect: bool,
    expected: str,
) -> None:
    from eventer_agent.agent.texts import EN
    from tests.integration.test_join import DANA, OWNER, _visitor
    from tests.integration.test_join import _desk as join_desk

    desk = join_desk(
        agent_db,
        admin,
        gateway,
        music=music,
        spotify_connect=_connect(agent_db, Clock()) if connect else None,
    )

    reply = desk.front.on_spotify(_visitor(OWNER if who == "owner" else DANA))

    assert reply.text == getattr(EN, expected)


async def test_the_host_gets_a_spotify_login_link(
    agent_db: Engine, admin: Any, gateway: McpGateway
) -> None:
    from eventer_agent.agent.texts import EN
    from tests.integration.test_join import OWNER, _visitor
    from tests.integration.test_join import _desk as join_desk

    connect = _connect(agent_db, Clock())
    desk = join_desk(agent_db, admin, gateway, music=True, spotify_connect=connect)

    reply = desk.front.on_spotify(_visitor(OWNER, "George"))

    assert reply.text == EN.spotify_connect.format(url=connect.url())
