"""The command line (cli.py). The bot itself is never started: `run` is replaced."""

import logging

import pytest

from eventer_agent import cli
from eventer_agent.agent.conversation import Account, Conversation
from eventer_agent.config import Settings, load_settings

ENV = {
    "TELEGRAM_BOT_TOKEN": "123456:secret-token-value",
    "ANTHROPIC_API_KEY": "sk-ant-secret",
    "EVENTER_TOKEN": "etk_secret",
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


def test_build_conversation_builds_without_connecting() -> None:
    # Act - builds the real Anthropic client and gateway; nothing connects yet
    conversation = cli.build_conversation(load_settings({**ENV, "OWNER_TELEGRAM_ID": "42"}))

    # Assert
    assert isinstance(conversation, Conversation)


@pytest.mark.anyio
async def test_only_the_owner_has_an_account_and_it_uses_eventer_token() -> None:
    # Arrange
    accounts = cli.build_accounts(load_settings({**ENV, "OWNER_TELEGRAM_ID": "42"}))

    # Act
    owner, stranger = await accounts.account_for(42), await accounts.account_for(43)

    # Assert
    assert (owner, stranger) == (Account(token=ENV["EVENTER_TOKEN"]), None)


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
    monkeypatch.setattr(cli, "build_application", lambda token, conversation: FakeApp())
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
