"""The hosted bot's web app (web.py) and the keep-warm pings. Telegram and eventer-mcp are
faked; requests go through the app in-process (no network, no port)."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime
from typing import Any

import anyio
import httpx2
import pytest
from pytest_check import check
from starlette.applications import Starlette
from telegram.error import NetworkError

from eventer_agent.bot.application import ALLOWED_UPDATES
from eventer_agent.gateway.keep_warm import KeepWarm
from eventer_agent.web import (
    SECRET_HEADER,
    RecentUpdates,
    StartupFailed,
    build_web_app,
)

pytestmark = pytest.mark.anyio

SECRET = "s" * 40
PUBLIC = "https://eventer-agent.onrender.com/"
UPDATE = {
    "update_id": 1001,
    "message": {
        "message_id": 1,
        "date": 1797000000,
        "chat": {"id": 7, "type": "private"},
        "from": {"id": 7, "is_bot": False, "first_name": "Dana"},
        "text": "hi",
    },
}


TOKEN_IN_TEXT = "https://api.telegram.org/bot123456:secret-token-value/setWebhook"


class FakeBot:
    def __init__(self, refuse_webhook: bool = False) -> None:
        self.webhook: dict[str, Any] = {}
        self.menus = 0
        self.refuse_webhook = refuse_webhook
        self.menu_hangs = False
        self.menu_breaks = False

    async def set_webhook(self, **kwargs: Any) -> None:
        if self.refuse_webhook:
            raise NetworkError(f"failed: {TOKEN_IN_TEXT}")  # Telegram's URL holds the token
        self.webhook = kwargs

    async def set_my_commands(
        self, commands: Any, language_code: str | None = None, scope: Any = None
    ) -> None:
        if self.menu_hangs:
            await anyio.sleep_forever()  # Telegram slow after a wake-up
        if self.menu_breaks:
            raise AttributeError("not a TelegramError")
        self.menus += 1

    async def set_my_description(self, text: str, language_code: str | None = None) -> None:
        pass

    async def set_my_short_description(self, text: str, language_code: str | None = None) -> None:
        pass


class FakeApplication:
    """What web.py uses of python-telegram-bot's Application."""

    def __init__(self, refuse_webhook: bool = False) -> None:
        self.bot = FakeBot(refuse_webhook)
        self.update_queue: Any = asyncio.Queue()
        self.bot_data: dict[str, Any] = {}
        self.calls: list[str] = []

    async def initialize(self) -> None:
        self.calls.append("initialize")

    async def start(self) -> None:
        self.calls.append("start")

    async def stop(self) -> None:
        self.calls.append("stop")

    async def shutdown(self) -> None:
        self.calls.append("shutdown")


class FakeKeepWarm:
    def __init__(self) -> None:
        self.running = False
        self.cancelled = False

    async def run(self) -> None:
        self.running = True
        try:
            await anyio.sleep_forever()
        finally:
            self.cancelled = True


@asynccontextmanager
async def _running(app: Starlette) -> AsyncIterator[httpx2.AsyncClient]:
    async with app.router.lifespan_context(app):
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://bot") as http:
            yield http


def _app(refuse_webhook: bool = False) -> tuple[Starlette, FakeApplication, FakeKeepWarm]:
    application, warm = FakeApplication(refuse_webhook), FakeKeepWarm()
    web = build_web_app(application, public_url=PUBLIC, secret=SECRET, keep_warm=warm)  # type: ignore[arg-type]
    return web, application, warm


def _post(http: httpx2.AsyncClient, body: Any, secret: str | None = SECRET) -> Any:
    headers = {} if secret is None else {SECRET_HEADER: secret}
    return http.post("/telegram/webhook", json=body, headers=headers)


async def test_startup_sets_the_webhook_menu_and_keep_warm_and_shutdown_undoes_it() -> None:
    # Arrange
    web, application, warm = _app()

    # Act
    async with _running(web):
        await anyio.sleep(0.01)
        running = (list(application.calls), warm.running)

    # Assert
    with check:
        assert application.bot.webhook == {
            "url": "https://eventer-agent.onrender.com/telegram/webhook",
            "secret_token": SECRET,
            "max_connections": 1,  # one at a time, in order (bot/updates.py does the rest)
            "allowed_updates": ALLOWED_UPDATES,
        }
    with check:
        assert application.bot.menus == 3  # en + he + ru
    with check:
        assert running == (["initialize", "start"], True)
    with check:
        assert (application.calls[-2:], warm.cancelled) == (["stop", "shutdown"], True)


async def test_a_slow_menu_never_delays_taking_updates() -> None:
    # Arrange
    web, application, _ = _app()
    application.bot.menu_hangs = True

    # Act - a menu awaited during startup would hang here
    with anyio.fail_after(5):
        async with _running(web) as http:
            answered = await _post(http, {"update_id": 1})
            running = list(application.calls)

    # Assert - updates were taken while the menu still waited; shutdown didn't hang on it
    with check:
        assert (running, answered.status_code) == (["initialize", "start"], 200)
    with check:
        assert application.calls[-2:] == ["stop", "shutdown"]


async def test_a_broken_menu_is_logged_and_the_bot_keeps_running(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Arrange
    web, application, _ = _app()
    application.bot.menu_breaks = True

    # Act
    async with _running(web):
        await anyio.sleep(0.01)

    # Assert
    with check:
        assert "menu not set: error=AttributeError at" in caplog.text
    with check:
        assert application.calls == ["initialize", "start", "stop", "shutdown"]


async def test_a_failed_startup_is_logged_by_type_and_never_with_its_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """uvicorn prints whatever error leaves the lifespan: it must not be Telegram's."""
    # Arrange
    web, application, warm = _app(refuse_webhook=True)

    # Act
    with caplog.at_level(logging.ERROR), pytest.raises(StartupFailed) as failed:
        async with _running(web):
            pass

    # Assert - our line says what and where; nothing carries the token; nothing started
    with check:
        assert "startup failed: error=NetworkError at web.py:" in caplog.text
    with check:
        assert "secret-token-value" not in caplog.text + str(failed.value)
    with check:
        assert failed.value.__cause__ is None and failed.value.__suppress_context__
    with check:
        assert ("start" in application.calls, warm.running) == (False, False)


async def test_an_update_that_cant_be_queued_is_logged_and_still_acknowledged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Acknowledged anyway: Telegram would resend it again and again."""
    # Arrange
    web, application, _ = _app()

    class BrokenQueue:
        async def put(self, update: Any) -> None:
            raise RuntimeError("hi")  # the guest's words must not reach the log

    # Act
    with caplog.at_level(logging.ERROR):
        async with _running(web) as http:
            application.update_queue = BrokenQueue()
            response = await _post(
                http, {**UPDATE, "message": {**UPDATE["message"], "text": "secret words"}}
            )

    # Assert
    assert (
        response.status_code,
        "webhook update not queued: error=RuntimeError at web.py:" in caplog.text,
        "secret words" in caplog.text,
    ) == (200, True, False)


async def test_an_update_with_the_secret_is_queued_and_answered_at_once() -> None:
    # Arrange
    web, application, _ = _app()

    # Act
    async with _running(web) as http:
        response = await _post(http, UPDATE)

    # Assert
    update = application.update_queue.get_nowait()
    assert (response.status_code, update.update_id, update.message.text) == (200, 1001, "hi")


@pytest.mark.parametrize("secret", [None, "wrong", SECRET[:-1]], ids=["missing", "wrong", "almost"])
async def test_without_the_right_secret_nothing_is_queued(secret: str | None) -> None:
    """Anyone can find the URL; only Telegram knows the secret."""
    # Arrange
    web, application, _ = _app()

    # Act
    async with _running(web) as http:
        response = await _post(http, UPDATE, secret=secret)

    # Assert
    assert (response.status_code, application.update_queue.qsize()) == (403, 0)


async def test_a_resent_update_is_answered_once() -> None:
    """Telegram resends an update it thinks got lost."""
    # Arrange
    web, application, _ = _app()

    # Act
    async with _running(web) as http:
        first, second = await _post(http, UPDATE), await _post(http, UPDATE)

    # Assert - both acknowledged, only one queued
    assert (first.status_code, second.status_code, application.update_queue.qsize()) == (
        200,
        200,
        1,
    )


@pytest.mark.parametrize("body", ["not json", '{"no": "update_id"}'], ids=["not_json", "no_id"])
async def test_a_broken_body_is_refused(body: str) -> None:
    # Arrange
    web, application, _ = _app()

    # Act
    async with _running(web) as http:
        response = await http.post(
            "/telegram/webhook", content=body, headers={SECRET_HEADER: SECRET}
        )

    # Assert
    assert (response.status_code, application.update_queue.qsize()) == (400, 0)


@pytest.mark.parametrize("method", ["GET", "POST"])
async def test_health_answers_without_telegram_or_a_database(method: str) -> None:
    """POST too: the keep-alive job must POST - Render doesn't wake a sleeping free service
    for a GET (it answers with its loading page), but holds a POST until it's up."""
    # Arrange
    web, _, _ = _app()

    # Act
    async with _running(web) as http:
        response = await http.request(method, "/health")

    # Assert
    assert (response.status_code, response.json()["status"]) == (200, "ok")


def test_recent_updates_forgets_the_oldest() -> None:
    # Arrange
    recent = RecentUpdates(size=2)

    # Act
    first = [recent.seen(n) for n in (1, 2, 3)]
    again = [recent.seen(n) for n in (3, 1)]

    # Assert - 3 is remembered; 1 fell out of the window
    assert (first, again) == ([False, False, False], [True, False])


# --- keep-warm -----------------------------------------------------------------------------


def _answering(status: int | Exception) -> Any:
    def answer(request: httpx2.Request) -> httpx2.Response:
        if isinstance(status, Exception):
            raise status
        return httpx2.Response(status)

    return lambda headers: httpx2.AsyncClient(transport=httpx2.MockTransport(answer))


def test_keep_warm_pings_eventer_mcps_health_route() -> None:
    assert (
        KeepWarm("https://eventer-mcp.onrender.com/mcp").health_url
        == "https://eventer-mcp.onrender.com/health"
    )


@pytest.mark.parametrize(
    ("answer", "ok", "logged"),
    [
        (200, True, ""),
        (503, False, "keep-warm ping failed: status=503"),
        (httpx2.ConnectError("refused"), False, "keep-warm ping failed: error=ConnectError"),
    ],
    ids=["awake", "struggling", "unreachable"],
)
async def test_a_failed_ping_is_logged_and_never_raised(
    caplog: pytest.LogCaptureFixture, answer: Any, ok: bool, logged: str
) -> None:
    # Act
    with caplog.at_level(logging.WARNING):
        result = await KeepWarm("http://mcp/mcp", make_http=_answering(answer)).ping()

    # Assert
    assert (result, logged in caplog.text) == (ok, True)


async def test_keep_warm_pings_at_once_then_again_and_again() -> None:
    # Arrange
    pings: list[str] = []

    def count(request: httpx2.Request) -> httpx2.Response:
        pings.append(str(request.url))
        return httpx2.Response(200)

    warm = KeepWarm(
        "http://mcp/mcp",
        every=0.01,
        make_http=lambda headers: httpx2.AsyncClient(transport=httpx2.MockTransport(count)),
    )

    # Act - run it briefly, then stop it like the shutdown does
    with anyio.move_on_after(0.05):
        await warm.run()

    # Assert - the first ping right away, more after
    assert len(pings) >= 3 and set(pings) == {"http://mcp/health"}


class FakeConnect:
    def __init__(self, ok: bool) -> None:
        self.ok = ok
        self.asked: list[tuple[str | None, str | None]] = []

    async def finish(self, code: str | None, state: str | None) -> bool:
        self.asked.append((code, state))
        return self.ok


@pytest.mark.parametrize(
    ("ok", "status", "says"), [(True, 200, "connected"), (False, 400, "again")]
)
async def test_spotify_sends_the_host_back_to_the_callback_page(
    ok: bool, status: int, says: str
) -> None:
    # Arrange
    application, warm, connect = FakeApplication(), FakeKeepWarm(), FakeConnect(ok)
    web = build_web_app(
        application,  # type: ignore[arg-type]
        public_url=PUBLIC,
        secret=SECRET,
        keep_warm=warm,  # type: ignore[arg-type]
        spotify_connect=connect,  # type: ignore[arg-type]
    )

    # Act
    async with _running(web) as http:
        page = await http.get("/spotify/callback", params={"code": "c", "state": "s"})

    # Assert
    with check:
        assert (page.status_code, says in page.text) == (status, True)
    with check:
        assert connect.asked == [("c", "s")]


async def test_without_spotify_the_callback_page_doesnt_exist() -> None:
    web, _, _ = _app()

    async with _running(web) as http:
        page = await http.get("/spotify/callback", params={"code": "c", "state": "s"})

    assert page.status_code == 404


async def test_cancelling_on_spotifys_page_says_so() -> None:
    connect = FakeConnect(True)
    web = build_web_app(
        FakeApplication(),  # type: ignore[arg-type]
        public_url=PUBLIC,
        secret=SECRET,
        keep_warm=FakeKeepWarm(),  # type: ignore[arg-type]
        spotify_connect=connect,  # type: ignore[arg-type]
    )

    async with _running(web) as http:
        page = await http.get("/spotify/callback", params={"error": "access_denied", "state": "s"})

    assert (page.status_code, "cancelled" in page.text, connect.asked) == (200, True, [])


# --- B9: POST /cron/daily ------------------------------------------------------------------

CRON = "c" * 40


class FakeReminders:
    def __init__(self, hang: bool = False) -> None:
        self.days: list[Any] = []
        self.hang = hang
        self.texts: list[tuple[int, str]] = []

    async def run(self, today: Any, send: Any) -> None:
        self.days.append(today)
        await send(7, "⏰ Tomorrow!")
        if self.hang:
            await anyio.sleep_forever()


def _cron_app(reminders: FakeReminders | None, secret: str | None = CRON) -> tuple[Starlette, Any]:
    application = FakeApplication()
    sent: list[tuple[int, str]] = []

    async def send_message(chat_id: int, text: str) -> None:
        sent.append((chat_id, text))

    application.bot.send_message = send_message  # type: ignore[attr-defined]
    web = build_web_app(
        application,  # type: ignore[arg-type]
        public_url=PUBLIC,
        secret=SECRET,
        keep_warm=FakeKeepWarm(),  # type: ignore[arg-type]
        reminders=reminders,  # type: ignore[arg-type]
        cron_secret=secret,
        today=lambda: date(2026, 12, 30),
        now=lambda: datetime(2026, 12, 30, 9, 0),  # before 10:00: the bot's own clock waits
    )
    return web, sent


async def test_the_daily_run_starts_with_the_secret_and_sends_through_the_bot() -> None:
    # Arrange
    reminders = FakeReminders()
    web, sent = _cron_app(reminders)

    # Act
    async with _running(web) as http:
        answer = await http.post("/cron/daily", headers={"X-Cron-Secret": CRON})
        await anyio.sleep(0.05)  # the run is in the background

    # Assert - answered at once; the run used today's date and the bot's send_message
    assert (answer.status_code, reminders.days, sent) == (
        202,
        [date(2026, 12, 30)],
        [(7, "⏰ Tomorrow!")],
    )


@pytest.mark.parametrize(
    ("secret", "given", "status"),
    [(CRON, "wrong" * 8, 403), (CRON, None, 403), (None, CRON, 404)],
    ids=["wrong secret", "no header", "not set up"],
)
async def test_the_daily_run_needs_the_secret(
    secret: str | None, given: str | None, status: int
) -> None:
    # Arrange
    reminders = FakeReminders()
    web, _ = _cron_app(reminders, secret)
    headers = {} if given is None else {"X-Cron-Secret": given}

    # Act
    async with _running(web) as http:
        answer = await http.post("/cron/daily", headers=headers)

    # Assert
    assert (answer.status_code, reminders.days) == (status, [])


async def test_a_second_call_while_a_run_is_going_is_refused() -> None:
    # Arrange
    reminders = FakeReminders(hang=True)
    web, _ = _cron_app(reminders)

    # Act
    async with _running(web) as http:
        first = await http.post("/cron/daily", headers={"X-Cron-Secret": CRON})
        await anyio.sleep(0.05)
        second = await http.post("/cron/daily", headers={"X-Cron-Secret": CRON})

    # Assert - and shutdown cancelled the hanging run (the lifespan ended)
    assert (first.status_code, second.status_code, len(reminders.days)) == (202, 409, 1)
