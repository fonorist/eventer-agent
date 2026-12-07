"""Shared test setup."""

import pytest


@pytest.fixture
def anyio_backend() -> str:
    """Async tests run on asyncio only (python-telegram-bot is asyncio-based)."""
    return "asyncio"
