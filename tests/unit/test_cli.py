"""The command line (cli.py). The bot itself is never started: `run` is replaced."""

import base64
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import pytest
from pytest_check import check
from sqlalchemy import create_engine, inspect
from telegram.error import InvalidToken, NetworkError

from eventer_agent import cli
from eventer_agent.bot.application import ALLOWED_UPDATES
from eventer_agent.config import Settings, load_settings
from eventer_agent.front import Front

ENV = {
    "TELEGRAM_BOT_TOKEN": "123456:secret-token-value",
    "ANTHROPIC_API_KEY": "sk-ant-secret",
    "EVENTER_ADMIN_KEY": "admin-secret-0123456789abcdefghijklmnop",
    "TOKEN_ENCRYPTION_KEY": base64.urlsafe_b64encode(b"k" * 32).decode(),
}
HOSTED_ENV = {
    **ENV,
    "WEBHOOK_URL": "https://bot.example",
    "WEBHOOK_SECRET": "w" * 40,
    "PORT": "10000",
    "BOT_DATABASE_URL": "postgresql://bot:pw@neon.example/agent",
    "EVENTER_MCP_URL": "https://eventer-mcp.example/mcp",
    "OWNER_TELEGRAM_ID": "42",
}


def _telegram(webhook_url: str = "") -> Any:
    async def check(token: str) -> cli.TelegramCheck:
        return cli.TelegramCheck(username="fonorist_eventer_bot", webhook_url=webhook_url)

    return check


def test_missing_settings_exit_2_with_a_fix_it_message(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Act
    code = cli.main(["run"], env={})

    # Assert
    assert (code, "TELEGRAM_BOT_TOKEN is not set" in capsys.readouterr().err) == (2, True)


def test_run_starts_the_bot_with_the_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    started: list[Settings] = []
    monkeypatch.setattr(cli, "run", started.append)

    # Act
    code = cli.main(["run"], env=ENV)

    # Assert
    assert (code, started) == (0, [load_settings(ENV)])


def test_a_command_is_required() -> None:
    # Act + Assert - argparse exits with 2 and prints usage
    with pytest.raises(SystemExit) as exit_info:
        cli.main([], env=ENV)
    assert exit_info.value.code == 2


def test_build_front_creates_the_tables_and_connects_nothing_else(tmp_path: Path) -> None:
    # Arrange - a database in a folder that doesn't exist yet
    url = f"sqlite:///{tmp_path / 'new' / 'agent.db'}"

    # Act - builds the real Anthropic client, gateway and admin client; nothing connects
    front = cli.build_front(load_settings({**ENV, "BOT_DATABASE_URL": url}))

    # Assert
    tables = inspect(create_engine(url)).get_table_names()
    assert (isinstance(front, Front), sorted(tables)) == (
        True,
        [
            "answercost",
            "eventdraft",
            "eventplaylist",
            "eventtrack",
            "pendingaction",
            "person",
            "personlang",
            "releasesent",
            "remindersent",
            "signup",
            "spotifylink",
            "turn",
        ],
    )


@pytest.mark.parametrize("owner", ["42", ""], ids=["owner_set", "no_owner"])
def test_run_sets_logging_then_polls(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, owner: str
) -> None:
    # Arrange
    calls: list[str] = []

    class FakeApp:
        def run_polling(self, allowed_updates: list[str]) -> None:
            calls.append(f"run_polling {allowed_updates}")

    monkeypatch.setattr(cli, "setup_logging", lambda settings: calls.append("logging"))

    async def telegram(token: str) -> cli.TelegramCheck:
        calls.append("get_me")
        return cli.TelegramCheck(username="fonorist_eventer_bot", webhook_url="")

    built: list[str | None] = []
    monkeypatch.setattr(cli, "check_telegram", telegram)
    monkeypatch.setattr(cli, "build_application", lambda token, front: FakeApp())

    def build_front(settings: Any, bot_username: str | None) -> Any:
        built.append(bot_username)
        return SimpleNamespace(spotify_connect=None)  # no Spotify: no local login page

    monkeypatch.setattr(cli, "build_front", build_front)
    settings = load_settings({**ENV, "OWNER_TELEGRAM_ID": owner})

    # Act
    with caplog.at_level(logging.INFO):
        cli.run(settings)

    # Assert - polling asks for the same update kinds as the webhook; without an owner, a
    # warning says how to find your id
    assert (calls, built) == (
        ["logging", "get_me", f"run_polling {ALLOWED_UPDATES}"],
        ["fonorist_eventer_bot"],
    )
    assert ("OWNER_TELEGRAM_ID is not set" in caplog.text) is (owner == "")


def test_run_refuses_the_hosted_bots_token(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Polling deletes the webhook: the real token used locally once would switch the
    hosted bot off until Render restarts it."""
    # Arrange
    polled: list[str] = []
    monkeypatch.setattr(cli, "check_telegram", _telegram("https://eventer-agent.onrender.com/x"))
    monkeypatch.setattr(cli, "build_parts", lambda settings: "parts")
    monkeypatch.setattr(cli, "build_reminders", lambda settings, parts: None)
    monkeypatch.setattr(cli, "build_announcer", lambda settings, parts: None)
    monkeypatch.setattr(
        cli,
        "build_front",
        lambda settings, bot_username, parts: SimpleNamespace(spotify_connect=None),
    )
    monkeypatch.setattr(cli, "build_application", lambda token, front: polled.append("built"))

    # Act
    code = cli.main(["run"], env=ENV)

    # Assert
    err = capsys.readouterr().err
    assert (code, "belongs to the hosted bot" in err, "DEV bot" in err, polled) == (
        2,
        True,
        True,
        [],
    )


def test_request_logs_that_could_contain_the_token_are_silenced() -> None:
    """HTTP libraries log each URL at INFO, and Telegram URLs contain the bot token."""
    # Arrange
    for name in cli.NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.NOTSET)

    # Act
    cli.setup_logging(load_settings({**ENV, "LOG_LEVEL": "DEBUG"}))

    # Assert
    assert {name: logging.getLogger(name).level for name in cli.NOISY_LOGGERS} == {
        "httpx": logging.WARNING,
        "httpcore": logging.WARNING,
        "httpx2": logging.WARNING,
        "httpcore2": logging.WARNING,
    }


@pytest.mark.anyio
async def test_telegram_says_who_the_bot_is_and_where_its_updates_go(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange - a Bot that answers getMe and getWebhookInfo without the network
    class FakeBot:
        username = "fonorist_eventer_bot"

        def __init__(self, token: str) -> None:
            self.token = token

        async def __aenter__(self) -> "FakeBot":
            return self

        async def __aexit__(self, *exc: object) -> None:
            return None

        async def get_webhook_info(self) -> Any:
            return SimpleNamespace(url="https://bot.example/telegram/webhook")

    monkeypatch.setattr(cli, "Bot", FakeBot)

    # Act
    found = await cli.check_telegram("123456:secret-token-value")

    # Assert
    assert found == cli.TelegramCheck(
        username="fonorist_eventer_bot", webhook_url="https://bot.example/telegram/webhook"
    )


def _fake_bot(error: Exception) -> type:
    class FailingBot:
        def __init__(self, token: str) -> None:
            pass

        async def __aenter__(self) -> "FailingBot":
            raise error

        async def __aexit__(self, *exc: object) -> None:
            return None

    return FailingBot


@pytest.mark.parametrize("command", ["run", "serve"])
def test_telegram_unreachable_at_start_exits_1_with_the_error_type_only(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    """Not started without a username (that bot would run all day with no invite links);
    exit 1 = Render restarts it and tries again."""
    # Arrange - the error's text carries the token, like Telegram's URLs do
    token = ENV["TELEGRAM_BOT_TOKEN"]
    monkeypatch.setattr(cli, "setup_logging", lambda settings: None)
    monkeypatch.setattr(cli, "Bot", _fake_bot(NetworkError(f"api.telegram.org/bot{token}")))

    # Act
    code = cli.main([command], env=HOSTED_ENV)

    # Assert
    err = capsys.readouterr().err
    assert (code, "couldn't reach Telegram (NetworkError)" in err, token in err) == (
        1,
        True,
        False,
    )


def test_a_rejected_token_exits_2_without_printing_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """python-telegram-bot puts the token in InvalidToken's text: never print it."""
    # Arrange
    token = ENV["TELEGRAM_BOT_TOKEN"]

    def rejected(settings: Settings) -> None:
        raise InvalidToken(f"The token `{token}` was rejected by the server.")

    monkeypatch.setattr(cli, "run", rejected)

    # Act
    code = cli.main(["run"], env=ENV)

    # Assert
    err = capsys.readouterr().err
    assert (code, "TELEGRAM_BOT_TOKEN was rejected" in err, token in err) == (2, True, False)


@pytest.mark.anyio
async def test_a_rejected_token_on_get_me_is_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    monkeypatch.setattr(cli, "Bot", _fake_bot(InvalidToken("rejected")))

    # Act + Assert - main turns it into the fixed message
    with pytest.raises(InvalidToken):
        await cli.check_telegram("123456:secret-token-value")


def test_serve_without_the_hosted_settings_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    # Act
    code = cli.main(["serve"], env=ENV)

    # Assert
    err = capsys.readouterr().err
    assert (code, "needs WEBHOOK_URL" in err, "BOT_DATABASE_URL" in err) == (2, True, True)


def test_serve_wires_the_web_app_and_listens_on_port(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    served: list[tuple[Any, str, int, Any]] = []
    monkeypatch.setattr(cli, "setup_logging", lambda settings: None)
    monkeypatch.setattr(cli, "check_telegram", _telegram("https://bot.example/telegram/webhook"))
    monkeypatch.setattr(cli, "build_parts", lambda settings: "parts")
    monkeypatch.setattr(cli, "build_reminders", lambda settings, parts: None)
    monkeypatch.setattr(cli, "build_announcer", lambda settings, parts: None)
    monkeypatch.setattr(
        cli,
        "build_front",
        lambda settings, bot_username, parts: SimpleNamespace(spotify_connect=None),
    )
    monkeypatch.setattr(cli, "build_application", lambda token, front: "application")

    def run(app: Any, *, host: str, port: int, log_config: Any, **options: Any) -> None:
        served.append((app, host, port, log_config))

    monkeypatch.setattr(cli.uvicorn, "run", run)

    # Act - the webhook already set (by the previous instance) is fine for `serve`
    code = cli.main(["serve"], env=HOSTED_ENV)

    # Assert - all interfaces (Render forwards to the container), Render's PORT, and
    # uvicorn logging through our handler (log_config None), not its own
    [(app, host, port, log_config)] = served
    assert (code, type(app).__name__, host, port, log_config) == (
        0,
        "Starlette",
        "0.0.0.0",
        10000,
        None,
    )


def _record(**fields: Any) -> logging.LogRecord:
    record = logging.LogRecord("uvicorn.error", logging.ERROR, __file__, 1, "msg", None, None)
    record.__dict__.update(fields)
    return record


def test_logs_never_carry_an_errors_text_or_traceback() -> None:
    """The last guard: a library's log.exception (or uvicorn's) keeps the error's type
    and place, never its text - it can hold the token or a guest's words."""
    # Arrange
    token = ENV["TELEGRAM_BOT_TOKEN"]
    try:
        raise NetworkError(f"api.telegram.org/bot{token}")
    except NetworkError as error:
        with_error = _record(
            msg="Exception in ASGI application", exc_info=(type(error), error, error.__traceback__)
        )
    traceback_text = _record(
        msg=f"Traceback (most recent call last):\n  ...\nNetworkError: bot{token}"
    )
    plain = _record(msg="webhook set; answering at %s", args=("https://bot.example",))
    shown = logging.Formatter("%(message)s")

    # Act
    lines = []
    for record in (with_error, traceback_text, plain):
        cli.NoErrorText().filter(record)
        lines.append(shown.format(record))

    # Assert
    with check:
        assert lines[0].startswith(
            "Exception in ASGI application error=NetworkError at test_cli.py:"
        )
    with check:
        assert lines[1] == "(traceback hidden: errors are logged by type and place)"
    with check:
        assert lines[2] == "webhook set; answering at https://bot.example"
    with check:
        assert not any(token in line for line in lines)


def test_setup_logging_puts_the_guard_on_the_handlers_once() -> None:
    # Arrange
    root = logging.getLogger()
    handler = logging.StreamHandler()
    root.addHandler(handler)
    try:
        # Act - twice, like two starts in one process
        cli.setup_logging(load_settings(ENV))
        cli.setup_logging(load_settings(ENV))

        # Assert
        assert sum(isinstance(f, cli.NoErrorText) for f in handler.filters) == 1
    finally:
        root.removeHandler(handler)


def _failing(text: str) -> Any:
    try:
        raise ValueError(text)
    except ValueError as error:
        return (type(error), error, error.__traceback__)


@pytest.mark.parametrize(
    ("msg", "args", "shown"),
    [
        (  # python-telegram-bot _application.py: the error's repr in the arguments
            "Fetching updates was aborted due to %r. Suppressing exception to ensure "
            "graceful shutdown.",
            (ValueError("guest wrote: secret words"),),
            "Fetching updates was aborted due to …. Suppressing exception",
        ),
        (  # python-telegram-bot: the whole Update (a guest's text) in the arguments
            "Error while building CallbackContext for update %s. Update will not be processed.",
            ("Update(message=Message(text='secret words'))",),
            "Error while building CallbackContext for update …. Update will not be processed.",
        ),
        (  # asyncio: the error's repr built into the message itself, no arguments
            "Task exception was never retrieved\nfuture: <Task finished "
            "exception=ValueError('secret words')>",
            None,
            "Task exception was never retrieved",
        ),
        (  # named placeholders and %% too
            "%(what)s failed at 100%% for %(who)s",
            ({"what": "secret words", "who": "secret words"},),
            "… failed at 100… for …",
        ),
    ],
    ids=["ptb_error_repr", "ptb_update", "asyncio_task", "named"],
)
def test_a_librarys_error_log_keeps_what_happened_not_the_text(
    msg: str, args: Any, shown: str
) -> None:
    """Libraries fill the error or the Update into the message: only the first line of the
    format string stays, placeholders blanked."""
    # Arrange
    record = _record(msg=msg, args=args, exc_info=_failing("secret words"))

    # Act
    cli.NoErrorText().filter(record)
    line = logging.Formatter("%(message)s").format(record)

    # Assert
    assert (shown in line, "error=ValueError at test_cli.py:" in line, "secret" in line) == (
        True,
        True,
        False,
    )


class FakeConnect:
    local = True

    def __init__(self) -> None:
        self.asked: list[tuple[str | None, str | None]] = []

    async def finish(self, code: str | None, state: str | None) -> bool:
        self.asked.append((code, state))
        return True


@pytest.mark.anyio
async def test_the_local_bot_serves_spotifys_redirect_while_it_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No pasting on the dev bot: Spotify's redirect to 127.0.0.1 lands on the bot."""
    import socket
    from unittest.mock import AsyncMock

    import httpx2

    # Arrange - a free port instead of 8888; PTB's own startup (the menu) still runs first
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    monkeypatch.setattr(cli, "LOCAL_CALLBACK_PORT", port)
    connect, menu = FakeConnect(), AsyncMock()
    application: Any = SimpleNamespace(post_init=menu, post_shutdown=None)
    cli._serve_local_callback(application, connect)  # type: ignore[arg-type]

    # Act - PTB's startup, Spotify's redirect, PTB's shutdown
    await application.post_init(application)
    async with httpx2.AsyncClient() as http:
        for _ in range(50):  # until uvicorn listens
            try:
                page = await http.get(
                    f"http://127.0.0.1:{port}/spotify/callback", params={"code": "c", "state": "s"}
                )
                break
            except httpx2.ConnectError:
                await anyio.sleep(0.05)
        other = await http.get(f"http://127.0.0.1:{port}/anything-else")
    await application.post_shutdown(application)

    # Assert - connected; the menu still set; nothing else served
    with check:
        assert (page.status_code, "connected" in page.text, connect.asked) == (
            200,
            True,
            [("c", "s")],
        )
    with check:
        menu.assert_awaited_once()
    with check:
        assert other.status_code == 404


@pytest.mark.anyio
async def test_a_taken_login_port_never_stops_the_bot(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Port 8888 held by another program (Jupyter's default): uvicorn exits - the bot
    must keep running (pasting the address still connects)."""
    import socket
    from unittest.mock import AsyncMock

    # Arrange - something already listens on the port
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        monkeypatch.setattr(cli, "LOCAL_CALLBACK_PORT", port)
        menu = AsyncMock()
        application: Any = SimpleNamespace(post_init=menu, post_shutdown=None)
        cli._serve_local_callback(application, FakeConnect())  # type: ignore[arg-type]

        # Act - PTB's startup and shutdown around it
        with anyio.fail_after(5):
            await application.post_init(application)
            await anyio.sleep(0.3)  # uvicorn tries to bind and gives up
            await application.post_shutdown(application)

    # Assert - said so, and nothing raised
    with check:
        menu.assert_awaited_once()
    with check:
        assert "spotify login page not started" in caplog.text


def test_remind_shows_the_days_reminders_without_sending(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    # Arrange - a dry run: nothing sent, nothing noted
    calls: list[Any] = []

    class FakeReminders:
        async def due(self, day: Any) -> Any:
            calls.append(day)
            return [], 0

    monkeypatch.setattr(cli, "build_reminders", lambda settings: FakeReminders())
    url = f"sqlite:///{tmp_path / 'agent.db'}"

    # Act
    code = cli.main(["remind", "--date", "2026-12-30"], env={**ENV, "BOT_DATABASE_URL": url})

    # Assert
    from datetime import date

    assert (code, calls, "Nothing sent." in capsys.readouterr().out) == (
        0,
        [date(2026, 12, 30)],
        True,
    )
