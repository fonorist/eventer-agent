"""Which tool calls wait for the person's tap (agent/policy.py)."""

import pytest
from mcp.types import Tool, ToolAnnotations

from eventer_agent.agent.policy import confirm_names, needs_confirmation


def _tool(name: str, annotations: ToolAnnotations | None) -> Tool:
    return Tool(name=name, input_schema={"type": "object"}, annotations=annotations)


@pytest.mark.parametrize(
    ("tool", "waits"),
    [
        (_tool("get_event", ToolAnnotations(read_only_hint=True)), False),
        (_tool("delete_item", ToolAnnotations(read_only_hint=False, destructive_hint=True)), True),
        (_tool("add_item", ToolAnnotations(read_only_hint=False, destructive_hint=False)), False),
        (  # money: confirmed even though the server doesn't call it destructive
            _tool("add_expense", ToolAnnotations(read_only_hint=False, destructive_hint=False)),
            True,
        ),
        (_tool("new_tool", None), True),  # says nothing: MCP's default is destructive
        (_tool("new_tool", ToolAnnotations(read_only_hint=False)), True),
        # read-only wins even on the money list (nothing changes)
        (_tool("add_expense", ToolAnnotations(read_only_hint=True)), False),
    ],
    ids=[
        "read_only",
        "destructive",
        "not_destructive",
        "money",
        "no_hints",
        "no_destructive_hint",
        "read_only_wins",
    ],
)
def test_what_waits_for_a_tap(tool: Tool, waits: bool) -> None:
    assert needs_confirmation(tool) is waits


@pytest.mark.anyio
async def test_the_real_servers_confirm_first_tools() -> None:
    """Pinned against eventer-mcp's real list: a changed annotation there (or a new
    destructive tool) shows up here, in review, instead of silently in production."""
    from eventer_mcp.app import build_server

    tools = await build_server().list_tools()

    assert sorted(confirm_names(tools)) == [
        "add_expense",
        "delete_expense",
        "delete_item",
        "delete_payment",
        "record_payment",
        "remove_guest",
        "santa_draw",
        "santa_reset",
        "santa_setup",
        "set_santa_participation",
        "update_event",
        "update_expense",
        "update_item",
    ]
