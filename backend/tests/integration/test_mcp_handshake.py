"""Integration tests for the MCP server handshake (TASK-501).

Uses the SDK's in-memory client/server transport: no network, database, Docker or OpenAI key.
A final test launches the real stdio entry point as a subprocess.
"""

import os
import sys
from pathlib import Path

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.memory import create_connected_server_and_client_session

from app.mcp.server import SERVER_NAME, get_server

BACKEND_DIR = Path(__file__).resolve().parents[2]


async def test_server_initializes() -> None:
    server = get_server()
    assert server.name == SERVER_NAME


async def test_handshake_returns_server_info_and_tools_capability() -> None:
    async with create_connected_server_and_client_session(get_server()._mcp_server) as client:
        result = await client.initialize()
    assert result.serverInfo.name == SERVER_NAME
    assert result.capabilities.tools is not None
    assert result.protocolVersion


async def test_client_lists_registered_tools() -> None:
    async with create_connected_server_and_client_session(get_server()._mcp_server) as client:
        listed = await client.list_tools()
    registered = {tool.name for tool in await get_server().list_tools()}
    assert {tool.name for tool in listed.tools} == registered


async def test_clean_disconnect_and_reconnect() -> None:
    server = get_server()._mcp_server
    for _ in range(2):  # server survives a client leaving; a new client can connect
        async with create_connected_server_and_client_session(server) as client:
            await client.send_ping()


async def test_stdio_entry_point_handshake() -> None:
    env = {
        **os.environ,
        "DATABASE_URL": "postgresql+asyncpg://u:p@localhost:5432/db",
        "OPENAI_API_KEY": "test-key-not-used",
    }
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "app.mcp.server"], env=env, cwd=BACKEND_DIR
    )
    with anyio.fail_after(30):
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            result = await session.initialize()
            tools = await session.list_tools()
    assert result.serverInfo.name == SERVER_NAME
    assert isinstance(tools.tools, list)
