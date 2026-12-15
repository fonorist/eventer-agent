"""The command line (cli.py). The bot itself is never started: `run` is replaced."""

import base64
import logging
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, inspect
from telegram.error import InvalidToken, NetworkError

from eventer_agent import cli
from eventer_agent.config import Settings, load_settings
from eventer_agent.front import Front

ENV = {
    "TELEGRAM_BOT_TOKEN": "123456:secret-token-value",
    "ANTHROPIC_API_KEY": "sk-ant-secret",
    "EVENTER_ADMIN_KEY": "admin-secret-0123456789abcdefghijklmnop",
    "TOKEN_ENCRYPTION_KEY": base64.urlsafe_b64encode(b"k" * 32).decode(),
}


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
        ["person", "signup", "turn"],
    )


@pytest.mark.parametrize("owner", ["42", ""], ids=["owner_set", "no_owner"])
def test_run_sets_logging_then_polls(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, owner: str
) -> None:
    # Arrange
    calls: list[str] = []

    class FakeApp:
        def run_polling(self) -> None:
            calls.append("run_polling")

    monkeypatch.setattr(cli, "setup_logging", lambda settings: calls.append("logging"))

    async def username(token: str) -> str:
        calls.append("get_me")
        return "fonorist_eventer_bot"

    built: list[str | None] = []
    monkeypatch.setattr(cli, "bot_username", username)
    monkeypatch.setattr(cli, "build_application", lambda token, front: FakeApp())
    monkeypatch.setattr(
        cli, "build_front", lambda settings, bot_username: built.append(bot_username)
    )
    settings = load_settings({**ENV, "OWNER_TELEGRAM_ID": owner})

    # Act
    with caplog.at_level(logging.INFO):
        cli.run(settings)

    # Assert - without an owner, a warning says how to find your id
    assert (calls, built) == (["logging", "get_me", "run_polling"], ["fonorist_eventer_bot"])
    assert ("OWNER_TELEGRAM_ID is not set" in caplog.text) is (owner == "")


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
async def test_the_bot_username_comes_from_telegram(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange - a Bot that answers getMe without the network
    class FakeBot:
        username = "fonorist_eventer_bot"

        def __init__(self, token: str) -> None:
            self.token = token

        async def __aenter__(self) -> "FakeBot":
            return self

        async def __aexit__(self, *exc: object) -> None:
            return None

    monkeypatch.setattr(cli, "Bot", FakeBot)

    # Act
    name = await cli.bot_username("123456:secret-token-value")

    # Assert
    assert name == "fonorist_eventer_bot"


def _fake_bot(error: Exception) -> type:
    class FailingBot:
        def __init__(self, token: str) -> None:
            pass

        async def __aenter__(self) -> "FailingBot":
            raise error

        async def __aexit__(self, *exc: object) -> None:
            return None

    return FailingBot


@pytest.mark.anyio
async def test_a_network_failure_on_get_me_still_starts_without_links(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # Arrange
    monkeypatch.setattr(cli, "Bot", _fake_bot(NetworkError("down")))

    # Act
    name = await cli.bot_username("123456:secret-token-value")

    # Assert
    assert (name, "bot username unknown" in caplog.text) == (None, True)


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
        await cli.bot_username("123456:secret-token-value")


def test_serve_without_webhook_settings_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    # Act
    code = cli.main(["serve"], env=ENV)

    # Assert
    assert (code, "needs WEBHOOK_URL" in capsys.readouterr().err) == (2, True)


def test_serve_wires_the_web_app_and_listens_on_port(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    served: list[tuple[Any, str, int]] = []

    async def username(token: str) -> str:
        return "fonorist_eventer_bot"

    monkeypatch.setattr(cli, "bot_username", username)
    monkeypatch.setattr(cli, "build_front", lambda settings, bot_username: "front")
    monkeypatch.setattr(cli, "build_application", lambda token, front: "application")
    monkeypatch.setattr(
        cli.uvicorn, "run", lambda app, host, port, log_level: served.append((app, host, port))
    )
    env = {**ENV, "WEBHOOK_URL": "https://bot.example", "WEBHOOK_SECRET": "w" * 40, "PORT": "10000"}

    # Act
    code = cli.main(["serve"], env=env)

    # Assert - all interfaces (Render forwards to the container), Render's PORT
    [(app, host, port)] = served
    assert (code, type(app).__name__, host, port) == (0, "Starlette", "0.0.0.0", 10000)
