"""The command line (cli.py). The bot itself is never started: `run` is replaced."""

import base64
import logging
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect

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
        ["message", "person", "signup"],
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
    monkeypatch.setattr(cli, "build_application", lambda token, front: FakeApp())
    monkeypatch.setattr(cli, "build_front", lambda settings: "front")
    settings = load_settings({**ENV, "OWNER_TELEGRAM_ID": owner})

    # Act
    with caplog.at_level(logging.INFO):
        cli.run(settings)

    # Assert - without an owner, a warning says how to find your id
    assert calls == ["logging", "run_polling"]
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
