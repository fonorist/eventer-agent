"""Keeps eventer-mcp awake while the bot is awake (the keep-alive policy in PLAN §0).

Render's free services sleep after 15 minutes without requests and take about a minute to
wake. An outside schedule (cron-job.org) pings only the BOT, 08:00-01:00 Israel time; while
the bot is awake, this task pings eventer-mcp's /health every 10 minutes from inside, so a
guest's message never waits for eventer-mcp to wake up too. At night both sleep.

A failed ping is logged (type only) and never stops the bot.
"""

import logging
from urllib.parse import urljoin

import anyio

from eventer_agent.gateway.mcp_client import MakeHttp, network_http

log = logging.getLogger(__name__)

EVERY_SECONDS = 10 * 60  # well inside Render's 15 idle minutes


class KeepWarm:
    def __init__(
        self,
        mcp_url: str,
        *,
        every: float = EVERY_SECONDS,
        make_http: MakeHttp = network_http,
    ) -> None:
        self.health_url = urljoin(mcp_url, "/health")  # http://host/mcp -> http://host/health
        self._every = every
        self._make_http = make_http

    async def ping(self) -> bool:
        """One ping. True if eventer-mcp answered 200."""
        try:
            async with self._make_http({}) as http:
                response = await http.get(self.health_url)
        except Exception as error:  # a failed ping must never stop the bot
            log.warning("keep-warm ping failed: error=%s", type(error).__name__)
            return False
        if response.status_code != 200:
            log.warning("keep-warm ping failed: status=%s", response.status_code)
            return False
        return True

    async def run(self) -> None:
        """Ping at once (wakes eventer-mcp together with the bot), then every 10 minutes,
        until cancelled."""
        while True:
            await self.ping()
            await anyio.sleep(self._every)
