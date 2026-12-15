"""DocuMind AI MCP server (TASK-501).

Builds the :class:`~mcp.server.fastmcp.FastMCP` instance that later tasks (TASK-502/503) attach
tools to, and exposes the ``stdio`` transport for local hosts such as Claude Desktop and Cursor.
The SSE transport is intentionally not implemented here (docs/TASKS.md schedules no task for it).

Launch as a standalone process with ``python -m app.mcp.server``. On stdio, **stdout carries only
MCP protocol frames**; all logging goes to stderr.
"""

import sys

from mcp.server.fastmcp import FastMCP

from app.core.config import ConfigurationError, get_settings
from app.core.logging import configure_logging
from app.mcp.tools import register_tools

SERVER_NAME = "DocuMind-AI"
SERVER_INSTRUCTIONS = (
    "DocuMind AI serves indexed API documentation. Use the registered tools to search "
    "documentation, list endpoints and inspect request/response schemas."
)

# Shared instance. Tools are attached here rather than by ``app.mcp.tools`` importing this
# module: under ``python -m app.mcp.server`` this file runs as ``__main__``, a second module
# object, and only an instance built in this file is the one that ``main()`` serves.
mcp = FastMCP(name=SERVER_NAME, instructions=SERVER_INSTRUCTIONS)
register_tools(mcp)


def get_server() -> FastMCP:
    """Return the process-wide MCP server (tools are registered on it at import time)."""
    return mcp


def main() -> None:
    """Run the MCP server over stdio until the client disconnects."""
    try:
        log_level = get_settings().log_level
    except ConfigurationError as exc:
        sys.stderr.write(f"DocuMind MCP server configuration error: {exc}\n")
        raise SystemExit(1) from exc
    # stderr only: stdout is reserved for the MCP protocol.
    configure_logging(log_level, stream=sys.stderr)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
