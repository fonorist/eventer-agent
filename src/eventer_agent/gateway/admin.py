"""Creates eventer-mcp users over plain HTTP: POST /admin/users with the admin key.

One eventer user per guest, created when they sign up. The answer holds the new user's
token - shown once, never again - which goes straight into the database, encrypted
(accounts.py). Neither the key nor the token is ever logged; errors carry only the status.

Not an MCP tool on purpose: no model can create users or see tokens.
"""

from dataclasses import dataclass, field
from urllib.parse import urljoin

from eventer_agent.gateway.mcp_client import MakeHttp, network_http


class AdminError(Exception):
    """eventer-mcp refused or failed (status only, never the body)."""

    def __init__(self, status: int) -> None:
        super().__init__(f"POST /admin/users answered {status}")
        self.status = status

    @property
    def server_trouble(self) -> bool:
        """Overloaded (429) or failing (5xx): worth trying again later - unlike a refused
        key (401), a switched-off endpoint (404) or a refused name (400)."""
        return self.status == 429 or self.status >= 500


@dataclass(frozen=True)
class NewEventerUser:
    user_id: str
    token: str = field(repr=False)


class AdminClient:
    def __init__(self, mcp_url: str, admin_key: str, *, make_http: MakeHttp = network_http) -> None:
        # Same server as MCP: http://host:8000/mcp -> http://host:8000/admin/users
        self._url = urljoin(mcp_url, "/admin/users")
        self._admin_key = admin_key
        self._make_http = make_http

    def __repr__(self) -> str:  # never shows the key
        return f"AdminClient({self._url!r})"

    async def create_user(self, display_name: str) -> NewEventerUser:
        """Raises AdminError (400 = the server didn't accept the name) or an httpx2 error
        (server unreachable / asleep)."""
        async with self._make_http({"X-Admin-Key": self._admin_key}) as http:
            response = await http.post(self._url, json={"name": display_name})
        if response.status_code != 201:
            raise AdminError(response.status_code)
        body = response.json()
        return NewEventerUser(user_id=body["user_id"], token=body["token"])
