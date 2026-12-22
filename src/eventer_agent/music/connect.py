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
import logging
import re
import time
from collections.abc import Awaitable, Callable
from urllib.parse import parse_qs, urlsplit

from eventer_agent.agent.errors import where
from eventer_agent.agent.texts import Lang
from eventer_agent.music.desk import MusicDesk
from eventer_agent.music.spotify import Spotify

log = logging.getLogger(__name__)

CALLBACK_PATH = "/spotify/callback"
LOCAL_CALLBACK_HOST, LOCAL_CALLBACK_PORT = "127.0.0.1", 8888
# Spotify allows http for 127.0.0.1; the local bot listens there while it runs (cli.run)
LOCAL_REDIRECT = f"http://{LOCAL_CALLBACK_HOST}:{LOCAL_CALLBACK_PORT}{CALLBACK_PATH}"
STATE_SECONDS = 15 * 60
Notify = Callable[[int, Lang], Awaitable[None]]  # (chat id, language)


class SpotifyConnect:
    def __init__(
        self,
        spotify: Spotify,
        desk: MusicDesk,
        public_url: str | None,
        key: str,
        now: Callable[[], float] = time.time,
    ) -> None:
        self._spotify = spotify
        self._desk = desk
        # None = the local bot: the host pastes the address back (see the top)
        self.local = public_url is None
        self.redirect_uri = (
            LOCAL_REDIRECT if public_url is None else public_url.rstrip("/") + CALLBACK_PATH
        )
        self._key = key.encode()
        self._now = now
        # Who asked last (chat, language): told in Telegram when the login lands. Set by
        # cli (it has the bot). In memory: after a restart the page alone says it.
        self.notify: Notify | None = None
        self._asker: tuple[int, Lang] | None = None

    def __repr__(self) -> str:  # never shows the key
        return "SpotifyConnect(...)"

    def _sign(self, stamp: str) -> str:
        # The app's secret doubles as the signing key: fine with the "spotify:" prefix (no
        # other message is ever signed with it). Not single-use: anyone who sees the link
        # within 15 minutes could connect THEIR Spotify - but Spotify's Personal tier only
        # lets the app's allowed users (George) log in. A one-time value in the database
        # would close it fully (later, if the app ever allows more users).
        return hmac.new(self._key, f"spotify:{stamp}".encode(), hashlib.sha256).hexdigest()

    async def connected(self) -> bool:
        return await self._desk.connected()

    def url(self, asker: tuple[int, Lang] | None = None) -> str:
        """The Spotify login link for the host, valid for STATE_SECONDS. `asker` (chat,
        language) hears "connected" in Telegram once the login lands."""
        if asker is not None:
            self._asker = asker
        stamp = str(int(self._now()))
        return self._spotify.authorize_url(self.redirect_uri, f"{stamp}.{self._sign(stamp)}")

    def state_ok(self, state: str) -> bool:
        stamp, _, signature = state.partition(".")
        if not stamp.isdecimal() or not hmac.compare_digest(signature, self._sign(stamp)):
            return False
        return 0 <= self._now() - int(stamp) <= STATE_SECONDS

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
        if not code or not state or not self.state_ok(state):
            log.info("spotify callback refused: no code, or a bad or old state")
            return False
        try:
            await self._desk.connect(code, self.redirect_uri)
        except Exception as error:
            log.error("spotify not connected: error=%s at %s", type(error).__name__, where(error))
            return False
        log.info("spotify connected")
        if tell and self.notify is not None and self._asker is not None:
            try:
                await self.notify(*self._asker)
            except Exception as error:  # the page says it anyway
                log.warning(
                    "connected, not told: error=%s at %s", type(error).__name__, where(error)
                )
        return True
