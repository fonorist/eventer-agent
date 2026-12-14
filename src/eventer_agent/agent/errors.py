"""What went wrong, in words the person can act on, and where (for the log).

Shared by the conversation (Claude answers) and the front desk (sign-up, join): both turn
any failure into one short message in the person's language, and both log the error TYPE
and file:line only - never its text, which can hold tool arguments or results.
"""

import traceback
from pathlib import Path

import anthropic
import anyio
import httpx2
from mcp import MCPError

from eventer_agent.agent.texts import Texts
from eventer_agent.gateway.admin import AdminError

# Failures of eventer-mcp or the way to it (HTTP, MCP protocol, server asleep, and the
# MCP transport's own stream errors when a connection drops).
PLANNER_ERRORS: tuple[type[BaseException], ...] = (
    httpx2.HTTPError,
    MCPError,
    OSError,
    anyio.BrokenResourceError,
    anyio.ClosedResourceError,
    anyio.EndOfStream,
)


def where(error: BaseException) -> str:
    """file:line of the last frames in OUR code (library frames say little), without any
    values. Falls back to the last frames anywhere."""
    frames = traceback.extract_tb(error.__traceback__)
    ours = [frame for frame in frames if "eventer_agent" in Path(frame.filename).parts]
    shown = (ours or frames)[-3:]
    return " < ".join(f"{Path(frame.filename).name}:{frame.lineno}" for frame in reversed(shown))


def failure_message(error: Exception, texts: Texts) -> str:
    if isinstance(error, anthropic.APIError):
        return texts.ai_trouble
    if isinstance(error, TimeoutError):  # before OSError: TimeoutError is an OSError
        return texts.too_slow
    if isinstance(error, PLANNER_ERRORS):
        return texts.planner_trouble
    if isinstance(error, AdminError) and error.server_trouble:
        return texts.planner_trouble  # eventer-mcp overloaded or failing: try again later
    return texts.our_bug  # incl. a refused admin key: our setup, not the guest's fault
