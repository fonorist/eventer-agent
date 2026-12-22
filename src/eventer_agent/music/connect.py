"""Connecting the host's Spotify, once (S1): /spotify gives the host a Spotify login link;
Spotify sends him back to <bot>/spotify/callback with a code, which the bot exchanges for
tokens (music/desk.py keeps the refresh token encrypted).

The link's `state` is signed with the app's secret and expires: a callback the bot didn't
start (someone else's code, an old link) is refused - otherwise anyone could connect THEIR
Spotify as the party's.
"""

import hashlib
import hmac
import logging
import time
from collections.abc import Callable

from eventer_agent.agent.errors import where
from eventer_agent.music.desk import MusicDesk
from eventer_agent.music.spotify import Spotify

log = logging.getLogger(__name__)

CALLBACK_PATH = "/spotify/callback"
STATE_SECONDS = 15 * 60


class SpotifyConnect:
    def __init__(
        self,
        spotify: Spotify,
        desk: MusicDesk,
        public_url: str,
        key: str,
        now: Callable[[], float] = time.time,
    ) -> None:
        self._spotify = spotify
        self._desk = desk
        self.redirect_uri = public_url.rstrip("/") + CALLBACK_PATH
        self._key = key.encode()
        self._now = now

    def __repr__(self) -> str:  # never shows the key
        return "SpotifyConnect(...)"

    def _sign(self, stamp: str) -> str:
        return hmac.new(self._key, f"spotify:{stamp}".encode(), hashlib.sha256).hexdigest()

    def url(self) -> str:
        """The Spotify login link for the host, valid for STATE_SECONDS."""
        stamp = str(int(self._now()))
        return self._spotify.authorize_url(self.redirect_uri, f"{stamp}.{self._sign(stamp)}")

    def state_ok(self, state: str) -> bool:
        stamp, _, signature = state.partition(".")
        if not stamp.isdecimal() or not hmac.compare_digest(signature, self._sign(stamp)):
            return False
        return 0 <= self._now() - int(stamp) <= STATE_SECONDS

    async def finish(self, code: str | None, state: str | None) -> bool:
        """The callback: True when the host's Spotify is connected. Never raises."""
        if not code or not state or not self.state_ok(state):
            log.warning("spotify callback refused: bad or old state")
            return False
        try:
            await self._desk.connect(code, self.redirect_uri)
        except Exception as error:
            log.error("spotify not connected: error=%s at %s", type(error).__name__, where(error))
            return False
        log.info("spotify connected")
        return True
