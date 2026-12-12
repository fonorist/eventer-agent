"""A real eventer-mcp (HTTP mode, temp SQLite file) running in-process for the tests.

Requests go through httpx2's ASGI transport: no port, no network, but the same path as
in production - bearer-token auth, the admin endpoint, stateless MCP. Users are created
through POST /admin/users exactly like the bot will do it (B2).
"""

from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx2
import pytest
from eventer_mcp import runtime
from eventer_mcp.config import Settings as McpSettings
from eventer_mcp.db import init_db, make_engine
from eventer_mcp.http_app import build_http_app
from sqlalchemy import Engine
from starlette.applications import Starlette

from eventer_agent import db as agent_db_module
from eventer_agent.gateway.admin import AdminClient
from eventer_agent.gateway.mcp_client import MakeHttp, McpGateway
from tests.fakes import NewUser

BASE = "http://127.0.0.1:8000"
ADMIN_KEY = "test-admin-key-0123456789abcdefghij"


@pytest.fixture
async def mcp_app(tmp_path: Path) -> AsyncIterator[Starlette]:
    url = f"sqlite:///{tmp_path / 'eventer.db'}"
    engine = make_engine(url)
    init_db(engine)
    settings = McpSettings(
        database_url=url, token=None, admin_key=ADMIN_KEY, database_url_given=True
    )
    rt = runtime.Runtime(settings=settings, transport="http", engine=engine)
    runtime.set_runtime(rt)
    app = build_http_app(rt)
    async with app.router.lifespan_context(app):  # starts the MCP session manager
        yield app
    engine.dispose()


@pytest.fixture
def asgi_http(mcp_app: Starlette) -> MakeHttp:
    """HTTP clients that talk to the in-process server instead of the network."""

    def make_http(headers: dict[str, str]) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=mcp_app), base_url=BASE, headers=headers
        )

    return make_http


@pytest.fixture
def gateway(asgi_http: MakeHttp) -> McpGateway:
    """The bot's real gateway, wired to the in-process server."""
    return McpGateway(f"{BASE}/mcp", make_http=asgi_http)


@pytest.fixture
def admin(asgi_http: MakeHttp) -> AdminClient:
    """The bot's real admin client (creates eventer users), wired to the in-process server."""
    return AdminClient(f"{BASE}/mcp", ADMIN_KEY, make_http=asgi_http)


@pytest.fixture
def agent_db(tmp_path: Path) -> Iterator[Engine]:
    """The bot's own database (a temp SQLite file), with its tables."""
    engine = agent_db_module.make_engine(f"sqlite:///{tmp_path / 'agent' / 'agent.db'}")
    agent_db_module.init_db(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def new_user(mcp_app: Starlette) -> NewUser:
    """`token = await new_user("George")` - a user created through the admin endpoint."""

    async def create(name: str) -> str:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=mcp_app), base_url=BASE
        ) as http:
            response = await http.post(
                "/admin/users", json={"name": name}, headers={"X-Admin-Key": ADMIN_KEY}
            )
        assert response.status_code == 201, response.text
        return response.json()["token"]

    return create
