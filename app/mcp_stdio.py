"""Stdio MCP server entry point — `onionoo-mcp` console script.

Use this when you want an MCP-native client like Claude Desktop or Cursor to
spawn a local subprocess and talk to it over stdio. The tools are the ones the
hosted `/mcp` endpoint serves; both come from `app.mcp_server.build_server`.
"""

from __future__ import annotations

import asyncio

from app.mcp_server import build_server
from app.services.onionoo_client import OnionooClient


async def _run_async() -> None:
    client = OnionooClient()
    try:
        await build_server(client).run_stdio_async()
    finally:
        await client.aclose()


def main() -> None:
    asyncio.run(_run_async())


if __name__ == "__main__":
    main()
