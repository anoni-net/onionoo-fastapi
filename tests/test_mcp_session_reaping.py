"""Stateful /mcp sessions must expire once idle (CVE-2026-59951).

The server runs the Streamable HTTP transport in stateful mode and does not set
`session_idle_timeout`, so the mcp SDK default is what protects the hosted
endpoint. Before mcp 1.30.0 that default was None (no timeout), so every
`initialize` left a session in memory for the life of the process. These tests
pin both halves: the running manager carries a finite default, and an idle
session really is reaped and its id refused afterwards.
"""

from __future__ import annotations

import math
import time

import pytest
import respx
from fastapi.testclient import TestClient
from mcp.server.fastmcp import FastMCP

from app.main import create_app
from app.mcp_server import build_server
from app.services.onionoo_client import OnionooClient
from tests.test_mcp import MCP_ACCEPT, _mcp_initialize


def _ping(client: TestClient, session_id: str) -> int:
    r = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 9, "method": "ping", "params": {}},
        headers={"Accept": MCP_ACCEPT, "mcp-session-id": session_id},
    )
    return r.status_code


def test_hosted_mcp_session_manager_has_finite_idle_timeout(
    app_client: TestClient,
) -> None:
    timeout = app_client.app.state.mcp_sessions.session_idle_timeout  # type: ignore[attr-defined]
    assert timeout is not None
    assert math.isfinite(timeout)
    assert timeout > 0


def test_idle_mcp_session_is_reaped(
    respx_mock: respx.MockRouter,  # noqa: ARG001
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def with_short_timeout(client: OnionooClient) -> FastMCP:
        server = build_server(client)
        server.settings.session_idle_timeout = 0.3
        return server

    monkeypatch.setattr("app.mcp_http.build_server", with_short_timeout)

    with TestClient(create_app()) as client:
        session_id = _mcp_initialize(client)
        assert _ping(client, session_id) == 200

        # Each ping resets the idle clock, so wait well past the timeout
        # between attempts instead of polling tightly.
        status = 200
        deadline = time.monotonic() + 5
        while status == 200 and time.monotonic() < deadline:
            time.sleep(0.8)
            status = _ping(client, session_id)

        assert status == 404
