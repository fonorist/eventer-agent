"""Connecting the host's Spotify, once (S1): /spotify gives the host a Spotify login link;
Spotify sends him back to <bot>/spotify/callback with a code, which the bot exchanges for
tokens (music/desk.py keeps the refresh token encrypted).

The local (dev) bot has no public page: its link sends the host back to LOCAL_REDIRECT
on his own PC, where the bot listens while it runs (cli.run) - so it connects at once
too. If that page can't start (the port is taken), the browser's address bar still holds
the code, and pasting that address to the bot connects (`finish_pasted`). (Register both
redirect URIs on the one Spotify app.)

The link's `state` is signed with the app's secret and expires: a callback the bot didn't
start (someone else's code, an old link) is refused - otherwise anyone could connect THEIR
Spotify as the party's.
"""

import hashlib
import hmac
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Literal, Protocol, cast
from urllib.parse import parse_qs, urlsplit

import anyio

from eventer_agent.agent.errors import where
from eventer_agent.agent.texts import Lang
from eventer_agent.gateway.mcp_client import ToolOutcome
from eventer_agent.music.desk import MusicDesk
from eventer_agent.music.spotify import Spotify

log = logging.getLogger(__name__)

CALLBACK_PATH = "/spotify/callback"
LOCAL_CALLBACK_HOST, LOCAL_CALLBACK_PORT = "127.0.0.1", 8888
# Spotify allows http for 127.0.0.1; the local bot listens there while it runs (cli.run)
LOCAL_REDIRECT = f"http://{LOCAL_CALLBACK_HOST}:{LOCAL_CALLBACK_PORT}{CALLBACK_PATH}"
STATE_SECONDS = 15 * 60
# "/spotify again": the login button even when connected (another account)
AGAIN_WORDS = frozenset({"again", "заново", "снова", "שוב"})
CHECK_SECONDS = 10.0  # each /spotify check (party? connected?)
Notify = Callable[[int, Lang], Awaitable[None]]  # (chat id, language)


class Caller(Protocol):
    async def call(self, name: str, arguments: dict[str, object]) -> ToolOutcome: ...


class Connector(Protocol):
    def connect(self, token: str) -> AbstractAsyncContextManager[Caller]: ...


OfferKind = Literal["no_account", "no_party", "already", "button"]


@dataclass(frozen=True)
class Offer:
    """What /spotify answers: a reason, or the login button's address."""

    kind: OfferKind
    url: str | None = None


class SpotifyConnect:
    def __init__(
        self,
        spotify: Spotify,
        desk: MusicDesk,
        public_url: str | None,
        key: str,
        *,
        gateway: Connector | None = None,
        now: Callable[[], float] = time.time,
    ) -> None:
        self._spotify = spotify
        self._desk = desk
        self._gateway = gateway  # eventer-mcp: does the host have a party? (offer)
        # None = the local bot: the host pastes the address back (see the top)
        self.local = public_url is None
        self.redirect_uri = (
            LOCAL_REDIRECT if public_url is None else public_url.rstrip("/") + CALLBACK_PATH
        )
        self._key = key.encode()
        self._now = now
        # Tells the host in Telegram when the login lands: who asked (chat, language)
        # travels INSIDE the signed state - nothing kept in memory, a restart loses
        # nothing. Set by cli once the Telegram bot exists (see `tell_with`).
        self._notify: Notify | None = None

    def __repr__(self) -> str:  # never shows the key
        return "SpotifyConnect(...)"

    def tell_with(self, notify: Notify) -> None:
        """How to tell the host "connected" in Telegram (cli: the bot is built after this)."""
        self._notify = notify

    def _sign(self, payload: str) -> str:
        # The app's secret doubles as the signing key: fine with the "spotify:" prefix (no
        # other message is ever signed with it). Not single-use: anyone who sees the link
        # within 15 minutes could connect THEIR Spotify - but Spotify's Personal tier only
        # lets the app's allowed users (George) log in. A one-time value in the database
        # would close it fully (later, if the app ever allows more users).
        return hmac.new(self._key, f"spotify:{payload}".encode(), hashlib.sha256).hexdigest()

    async def connected(self) -> bool:
        return await self._desk.connected()

    async def offer(
        self, *, owner_token: str | None, chat_id: int, lang: Lang, again: bool
    ) -> Offer:
        """What /spotify answers the host: send /start first (no account); create a party
        first (music is only for his parties); "already connected" (a WORKING login -
        a revoked one counts as not connected); or the login button. `again` = /spotify
        again: the button anyway (another account). Best effort: if a check can't be
        made, the button."""
        if owner_token is None:
            return Offer("no_account")
        if not await self._has_a_party(owner_token):
            return Offer("no_party")
        if not again and await self._connected_quietly():
            return Offer("already")
        return Offer("button", self.url((chat_id, lang)))

    async def _has_a_party(self, owner_token: str) -> bool:
        if self._gateway is None:
            return True
        try:
            with anyio.fail_after(CHECK_SECONDS):
                async with self._gateway.connect(owner_token) as mcp:
                    listed = await mcp.call("list_my_events", {})
            events = None if listed.is_error else json.loads(listed.text).get("events")
        except Exception as error:  # only shapes the message; music/tools.py checks for real
            log.warning(
                "host's events not read: error=%s at %s", type(error).__name__, where(error)
            )
            return True
        return not isinstance(events, list) or bool(events)

    async def _connected_quietly(self) -> bool:
        try:
            with anyio.fail_after(CHECK_SECONDS):
                return await self.connected()
        except Exception as error:  # then offer the button
            log.warning(
                "spotify state not read: error=%s at %s", type(error).__name__, where(error)
            )
            return False

    def url(self, asker: tuple[int, Lang] | None = None) -> str:
        """The Spotify login link for the host, valid for STATE_SECONDS. `asker` (chat,
        language) hears "connected" in Telegram once the login lands - it's part of the
        signed state."""
        chat, lang = asker if asker is not None else (0, "en")
        payload = f"{int(self._now())}.{chat}.{lang}"
        return self._spotify.authorize_url(self.redirect_uri, f"{payload}.{self._sign(payload)}")

    def asker_of(self, state: str) -> tuple[int, Lang] | None:
        """Who asked, from a state this bot signed and that hasn't expired - else None."""
        parts = state.split(".")
        if len(parts) != 4:
            return None
        stamp, chat, lang, signature = parts
        payload = f"{stamp}.{chat}.{lang}"
        if not stamp.isdecimal() or not hmac.compare_digest(signature, self._sign(payload)):
            return None
        if not 0 <= self._now() - int(stamp) <= STATE_SECONDS:
            return None
        if not chat.lstrip("-").isdecimal() or lang not in ("en", "he", "ru"):
            return None
        return int(chat), cast(Lang, lang)

    def state_ok(self, state: str) -> bool:
        return self.asker_of(state) is not None

    async def finish_pasted(self, address: str) -> bool:
        """The local bot: the address the browser showed after Spotify's login."""
        match = re.search(r"\S*" + re.escape(self.redirect_uri) + r"\S*", address)
        parts = urlsplit(match.group(0) if match else address.strip())
        if f"{parts.scheme}://{parts.netloc}{parts.path}" != self.redirect_uri:
            return False
        query = parse_qs(parts.query)
        code, state = query.get("code", [None])[0], query.get("state", [None])[0]
        return await self.finish(code, state, tell=False)  # the reply itself says it

    async def finish(self, code: str | None, state: str | None, *, tell: bool = True) -> bool:
        """The callback: True when the host's Spotify is connected; then the host is told
        in Telegram too (`tell`). Never raises."""
        asker = self.asker_of(state) if state else None
        if not code or asker is None:
            log.info("spotify callback refused: no code, or a bad or old state")
            return False
        try:
            await self._desk.connect(code, self.redirect_uri)
        except Exception as error:
            log.error("spotify not connected: error=%s at %s", type(error).__name__, where(error))
            return False
        log.info("spotify connected")
        chat, lang = asker
        if tell and self._notify is not None and chat:
            try:
                await self._notify(chat, lang)
            except Exception as error:  # the page says it anyway
                log.warning(
                    "connected, not told: error=%s at %s", type(error).__name__, where(error)
                )
        return True
