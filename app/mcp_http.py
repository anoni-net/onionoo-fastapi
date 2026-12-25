"""The `/mcp` route: hands Streamable HTTP requests to the running MCP session manager.

`FastMCP.streamable_http_app()` returns a whole Starlette app. Mounting it under `/mcp`
would either serve `/mcp/mcp` or answer `POST /mcp` with a redirect, so this registers a
plain route at the exact path the hosted connector uses, with and without a trailing slash.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from app.mcp_server import build_server
from app.services.onionoo_client import OnionooClient

MCP_PATH = "/mcp"
# With the trailing slash too: Starlette would otherwise redirect `/mcp/` to an absolute URL
# built from the scheme it sees, which is http:// behind a TLS-terminating proxy.
MCP_PATHS = (MCP_PATH, f"{MCP_PATH}/")


class _McpEndpoint:
    """ASGI endpoint for `/mcp`. `__name__` is what SlowAPI identifies a route by."""

    __name__ = "mcp_endpoint"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await scope["app"].state.mcp_sessions.handle_request(scope, receive, send)


def add_mcp_route(app: FastAPI) -> None:
    for path in MCP_PATHS:
        app.router.routes.append(
            Route(
                path,
                endpoint=_McpEndpoint(),
                methods=["GET", "POST", "DELETE"],
                include_in_schema=False,
            )
        )


@asynccontextmanager
async def run_mcp(app: FastAPI, client: OnionooClient) -> AsyncIterator[None]:
    """Run the MCP server for the lifetime of the app.

    Built here rather than in `create_app` because a session manager can only run once,
    while an app's lifespan may be entered again.
    """
    server = build_server(client)
    server.streamable_http_app()  # creates the session manager
    async with server.session_manager.run():
        app.state.mcp_sessions = server.session_manager
        yield
