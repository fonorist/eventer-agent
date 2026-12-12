"""MCP tool definitions -> Claude tool definitions.

Only name, description and input schema go to Claude: annotations (read-only,
destructive) are for the bot's own policy (B3/B4), and the output schema isn't needed -
the result arrives as text.
"""

from collections.abc import Sequence

from anthropic.types import ToolParam
from mcp.types import Tool


def to_claude_tool(tool: Tool) -> ToolParam:
    return {
        "name": tool.name,
        "description": tool.description or "",
        "input_schema": tool.input_schema,
    }


def to_claude_tools(tools: Sequence[Tool]) -> list[ToolParam]:
    """Keeps the given order (the gateway sorts by name, which keeps the prompt cache valid)."""
    return [to_claude_tool(tool) for tool in tools]
