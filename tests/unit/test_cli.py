"""The command line (cli.py). The bot itself is never started: `run` is replaced."""

import logging

import pytest

from eventer_agent import cli
from eventer_agent.config import Settings

TOKEN = "123456:secret-token-value"


def test_missing_token_exits_2_with_a_fix_it_message(capsys: pytest.CaptureFixture[str]) -> None:
    # Act
    code = cli.main(["run"], env={})

    # Assert
    assert code == 2
    assert "TELEGRAM_BOT_TOKEN is not set" in capsys.readouterr().err


def test_run_starts_the_bot_with_the_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    started: list[Settings] = []
    monkeypatch.setattr(cli, "run", started.append)

    # Act
    code = cli.main(["run"], env={"TELEGRAM_BOT_TOKEN": TOKEN, "LOG_LEVEL": "debug"})

    # Assert
    assert code == 0
    assert started == [Settings(telegram_bot_token=TOKEN, log_level="DEBUG")]


def test_a_command_is_required() -> None:
    # Act + Assert - argparse exits with 2 and prints usage
    with pytest.raises(SystemExit) as exit_info:
        cli.main([], env={"TELEGRAM_BOT_TOKEN": TOKEN})
    assert exit_info.value.code == 2


def test_run_uses_polling_after_logging_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    calls: list[str] = []

    class FakeApp:
        def run_polling(self) -> None:
            calls.append("run_polling")

    monkeypatch.setattr(cli, "setup_logging", lambda settings: calls.append("logging"))
    monkeypatch.setattr(cli, "build_application", lambda settings: FakeApp())

    # Act
    cli.run(Settings(telegram_bot_token=TOKEN))

    # Assert
    assert calls == ["logging", "run_polling"]


def test_request_logs_that_contain_the_token_are_silenced() -> None:
    """httpx logs each URL at INFO, and Telegram URLs contain the bot token."""
    # Arrange
    for name in cli.NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.NOTSET)

    # Act
    cli.setup_logging(Settings(telegram_bot_token=TOKEN, log_level="DEBUG"))

    # Assert
    assert {name: logging.getLogger(name).level for name in cli.NOISY_LOGGERS} == {
        "httpx": logging.WARNING,
        "httpcore": logging.WARNING,
    }
