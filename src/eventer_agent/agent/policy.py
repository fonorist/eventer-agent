"""Which tool calls wait for the person's tap (B4; the group allow-list comes in B3).

Confirm first (PLAN §2.3): every tool the server marks destructive, plus the money and
Santa tools. The server's annotations are read, so a new destructive tool on eventer-mcp is
confirmed automatically. A tool that doesn't say (no annotation) counts as destructive,
as in MCP - unless it's read-only. Read-only tools never wait.
"""

from collections.abc import Sequence

from mcp.types import Tool

# Not destructive on the server, but money or the Santa draw: the person taps first.
CONFIRM_ALWAYS = frozenset(
    {"add_expense", "update_expense", "record_payment", "delete_payment", "santa_draw"}
)


def needs_confirmation(tool: Tool) -> bool:
    hints = tool.annotations
    if hints is not None and hints.read_only_hint:
        return False
    if tool.name in CONFIRM_ALWAYS:
        return True
    return hints is None or hints.destructive_hint is not False


def confirm_names(tools: Sequence[Tool]) -> frozenset[str]:
    return frozenset(tool.name for tool in tools if needs_confirmation(tool))
