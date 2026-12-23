"""Tests for the MCP server as the stdio entry point (app/mcp_stdio.py) runs it.

Most tests build the server in process and exercise `list_tools` / `call_tool`
directly, with upstream Onionoo calls mocked via respx. One spawns the real
entry point, because only a subprocess shows whether stdout stays valid JSON-RPC.
"""

from __future__ import annotations

import json
import subprocess
import sys

import httpx
import pytest
import respx

from app import __version__
from app.mcp_server import build_server
from app.services.onionoo_client import OnionooClient

EXPECTED_TOOLS = {
    "find_relay",
    "get_relay_health",
    "top_relays_by_bandwidth",
    "compare_relays",
    "country_summary",
    "aggregate_relays",
    "get_summary",
    "get_details",
    "get_bandwidth",
    "get_weights",
    "get_clients",
    "get_uptime",
    "aggregate_countries",
    "aggregate_as",
    "aggregate_flags",
}


@pytest.mark.asyncio
async def test_stdio_server_registers_expected_tools() -> None:
    client = OnionooClient()
    server = build_server(client)
    try:
        tools = await server.list_tools()
        names = {t.name for t in tools}
        assert names == EXPECTED_TOOLS, f"unexpected tools: {names ^ EXPECTED_TOOLS}"
        for t in tools:
            assert t.description and len(t.description) > 40
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_stdio_find_relay_routes_through_onionoo_client(
    respx_mock: respx.MockRouter,
) -> None:
    """call_tool('find_relay', ...) should hit the mocked upstream and return relays."""
    respx_mock.get("/details").mock(
        return_value=httpx.Response(
            200,
            json={
                "version": "9.0",
                "relays_published": "2026-05-15 12:00:00",
                "bridges_published": "2026-05-15 12:00:00",
                "relays": [
                    {
                        "nickname": "moria1",
                        "fingerprint": "9695DFC35FFEB861329B9F1AB04C46397020CE31",
                        "running": True,
                        "country": "us",
                        "as": "AS3",
                        "flags": ["Authority", "Fast"],
                    }
                ],
                "bridges": [],
            },
        )
    )

    client = OnionooClient()
    server = build_server(client)
    try:
        result = await server.call_tool("find_relay", {"query": "moria"})
    finally:
        await client.aclose()

    # FastMCP returns a list of content blocks; the JSON payload is in `.text`.
    payload = json.loads(result[0].text)
    assert payload["matched_via"] == "search"
    assert payload["relays"][0]["nickname"] == "moria1"


def test_stdio_entry_point_speaks_json_rpc_over_stdout() -> None:
    """Spawn the real process: anything but JSON-RPC on stdout breaks the client."""
    messages = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    with subprocess.Popen(
        [sys.executable, "-m", "app.mcp_stdio"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    ) as proc:
        assert proc.stdin and proc.stdout
        for message in messages:
            proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()
        # Read both replies before closing stdin, which is what ends the server.
        initialized, listed = (json.loads(proc.stdout.readline()) for _ in range(2))
        proc.stdin.close()
        proc.wait(timeout=15)

    assert initialized["result"]["serverInfo"] == {"name": "Onionoo MCP", "version": __version__}
    assert {t["name"] for t in listed["result"]["tools"]} == EXPECTED_TOOLS
