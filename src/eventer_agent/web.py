"""The hosted bot: a small web app Telegram pushes updates to (a webhook), on Render.

    POST /telegram/webhook   Telegram -> us. Checked by the secret header Telegram sends back
                             (set with setWebhook); answered 200 at once - the update goes on
                             python-telegram-bot's queue and is answered in the background
                             (bot/updates.py keeps each chat in order).
    GET  /health             For the keep-alive schedule and Render's health check: no
                             Telegram, no database - just "the process is up".

Startup (lifespan): Telegram's getMe -> the command menu -> setWebhook (max_connections=1:
updates are handed to us one at a time, in order; the work happens on the queue anyway)
-> start the update processing and the keep-warm pings. Shutdown in reverse.

ONE process only: each chat's order and the locks live in memory (bot/updates.py).
"""

import asyncio
import hmac
import json
import logging
from collections import deque
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from datetime import date, datetime

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route
from telegram import Update
from telegram.ext import Application

from eventer_agent import __version__
from eventer_agent.agent.errors import where
from eventer_agent.agent.prompts import TIMEZONE, today_in_israel
from eventer_agent.bot.application import ALLOWED_UPDATES, set_menu
from eventer_agent.gateway.keep_warm import KeepWarm
from eventer_agent.music.connect import CALLBACK_PATH, SpotifyConnect
from eventer_agent.reminders import Job, Reminders, run_daily

log = logging.getLogger(__name__)
CRON_PATH = "/cron/daily"
CRON_HEADER = "X-Cron-Secret"

WEBHOOK_PATH = "/telegram/webhook"
SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"
CONNECTED_PAGE = (
    "<!doctype html><meta charset=utf-8><title>EventerBot</title>"
    "<p style='font:18px sans-serif;margin:3em'>Spotify is connected ✅<br>"
    "You can close this page and go back to Telegram.</p>"
    "<script>setTimeout(function () { window.close(); }, 1500);</script>"  # if allowed
)
NOT_CONNECTED_PAGE = (
    "<!doctype html><meta charset=utf-8><title>EventerBot</title>"
    "<p style='font:18px sans-serif;margin:3em'>That didn't work (an old or wrong link?).<br>"
    "Send /spotify to the bot again and open the new link.</p>"
)
CANCELLED_PAGE = (
    "<!doctype html><meta charset=utf-8><title>EventerBot</title>"
    "<p style='font:18px sans-serif;margin:3em'>Spotify wasn't connected (cancelled).<br>"
    "Send /spotify to the bot again whenever you want.</p>"
)
RECENT_UPDATES = 1000  # remembered update ids: Telegram resends an update it thinks got lost


class StartupFailed(RuntimeError):
    """Startup didn't finish; the reason is logged just before (by type and place). Raised
    from None and without the original's text: uvicorn prints what reaches it, and an
    error's text can hold the bot token (Telegram's URLs contain it)."""

    def __init__(self) -> None:
        super().__init__("startup failed - see the line logged before this one")


class RecentUpdates:
    """The last N update ids, so a resent update isn't answered twice."""

    def __init__(self, size: int = RECENT_UPDATES) -> None:
        self._order: deque[int] = deque()
        self._ids: set[int] = set()
        self._size = size

    def seen(self, update_id: int) -> bool:
        """True if this id came before; remembers it otherwise."""
        if update_id in self._ids:
            return True
        self._ids.add(update_id)
        self._order.append(update_id)
        if len(self._order) > self._size:
            self._ids.discard(self._order.popleft())
        return False


async def _spotify_page(connect: SpotifyConnect, request: Request) -> Response:
    """Spotify sends the host back here after /spotify's login (S1)."""
    params = request.query_params
    if params.get("error"):  # the host pressed Cancel on Spotify's page
        return HTMLResponse(CANCELLED_PAGE, status_code=200)
    done = await connect.finish(params.get("code"), params.get("state"))
    return HTMLResponse(
        CONNECTED_PAGE if done else NOT_CONNECTED_PAGE, status_code=200 if done else 400
    )


def build_local_callback_app(connect: SpotifyConnect) -> Starlette:
    """The local (dev) bot's only web page: Spotify's redirect to 127.0.0.1:8888 lands
    here and connects at once (pasting the address stays as the fallback)."""

    async def page(request: Request) -> Response:
        return await _spotify_page(connect, request)

    return Starlette(routes=[Route(CALLBACK_PATH, page, methods=["GET"])])


async def _set_menu_quietly(application: Application) -> None:
    """set_menu already logs Telegram's refusals; anything else is logged here by type and
    place - a background task's error would otherwise only show at shutdown."""
    try:
        await set_menu(application)
    except Exception as error:  # noqa: BLE001 - the menu never stops the bot
        log.warning("menu not set: error=%s at %s", type(error).__name__, where(error))


def build_web_app(
    application: Application,
    *,
    public_url: str,
    secret: str,
    keep_warm: KeepWarm,
    spotify_connect: SpotifyConnect | None = None,
    reminders: Reminders | None = None,
    cron_secret: str | None = None,
    today: Callable[[], date] = today_in_israel,
    now: Callable[[], datetime] = lambda: datetime.now(TIMEZONE),
    announcer: Job | None = None,
) -> Starlette:
    recent = RecentUpdates()
    running: set[asyncio.Task[object]] = set()  # a /cron/daily run (at most one at a time)

    async def send(chat_id: int, text: str) -> None:
        await application.bot.send_message(chat_id=chat_id, text=text)

    async def send_html(chat_id: int, text: str) -> None:  # the patch notes (releases.py)
        await application.bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML")

    async def webhook(request: Request) -> Response:
        # Constant-time compare: the header is the only thing that says "this is Telegram".
        given = request.headers.get(SECRET_HEADER, "")
        if not hmac.compare_digest(given.encode(), secret.encode()):
            return Response(status_code=403)
        try:
            update = Update.de_json(await request.json(), application.bot)
        except (json.JSONDecodeError, ValueError, TypeError, KeyError):
            return Response(status_code=400)
        try:
            if update is not None and not recent.seen(update.update_id):
                await application.update_queue.put(update)
        except Exception as error:  # noqa: BLE001 - logged here by type and place, not by uvicorn
            # 200 anyway: Telegram would resend the same update again and again.
            log.error(
                "webhook update not queued: error=%s at %s", type(error).__name__, where(error)
            )
        return Response(status_code=200)

    async def spotify_callback(request: Request) -> Response:
        if spotify_connect is None:
            return Response(status_code=404)
        return await _spotify_page(spotify_connect, request)

    async def cron_daily(request: Request) -> Response:
        """B9, optional: run the day's reminders NOW (a manual or outside trigger; the bot's
        own clock already runs them, `reminders.run_daily`). Needs the secret header; answers
        at once (202) and runs in the background; a second call while a run is going gets
        409, and a run the same day sends nothing twice anyway."""
        if reminders is None or cron_secret is None:
            return Response(status_code=404)
        given = request.headers.get(CRON_HEADER, "")
        if not hmac.compare_digest(given.encode(), cron_secret.encode()):
            return Response(status_code=403)
        if running:
            return Response(status_code=409)
        daily = reminders  # narrowed above

        async def work() -> object:
            try:
                return await daily.run(today(), send)
            except Exception as error:  # noqa: BLE001 - logged by type and place only
                log.error("reminders failed: error=%s at %s", type(error).__name__, where(error))
                return None

        task = asyncio.get_running_loop().create_task(work())
        running.add(task)
        task.add_done_callback(running.discard)
        return JSONResponse({"started": True}, status_code=202)

    async def health(request: Request) -> Response:
        return JSONResponse({"status": "ok", "version": __version__})

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        try:
            await application.initialize()  # getMe: a checked token
            await application.bot.set_webhook(
                url=public_url.rstrip("/") + WEBHOOK_PATH,
                secret_token=secret,
                max_connections=1,
                allowed_updates=ALLOWED_UPDATES,
            )
            await application.start()  # takes updates off the queue (bot/updates.py)
        except Exception as error:
            # Logged here by type and place; uvicorn then exits (Render restarts the service).
            log.error("startup failed: error=%s at %s", type(error).__name__, where(error))
            raise StartupFailed from None
        log.info("webhook set; answering at %s%s", public_url.rstrip("/"), WEBHOOK_PATH)
        # A plain background task, not a task group: yielding inside a task group from an
        # async generator is fragile (the lifespan is one).
        loop = asyncio.get_running_loop()
        warm = loop.create_task(keep_warm.run())
        # The command menu and the profile texts (post_init only runs under run_polling /
        # run_webhook): in the background, AFTER updates are taken - 9 Telegram calls that
        # change only with a deploy must not delay the first answer after a wake-up.
        menu = loop.create_task(_set_menu_quietly(application))
        # B9: the bot's own clock - the day's reminders from 10:00 (and after a late wake-up)
        background = [menu, warm]
        if reminders is not None:
            daily = run_daily(reminders, send, now=now, also=announcer, also_send=send_html)
            background.append(loop.create_task(daily))
        try:
            yield
        finally:
            for task in (*background, *running):
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            await application.stop()
            await application.shutdown()

    return Starlette(
        routes=[
            Route(WEBHOOK_PATH, webhook, methods=["POST"]),
            # POST too: Render answers a GET to a SLEEPING free service with its big
            # "Application loading" page and doesn't wake it; a POST is held until the
            # service is up (like Telegram's webhook). The keep-alive job pings with POST.
            Route("/health", health, methods=["GET", "POST"]),
            Route(CALLBACK_PATH, spotify_callback, methods=["GET"]),
            Route(CRON_PATH, cron_daily, methods=["POST"]),
        ],
        lifespan=lifespan,
    )
