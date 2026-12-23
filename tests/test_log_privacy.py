"""Logs must not record what a user searched for.

The app runs in a subprocess: structlog binds to the stdout it first sees, so capturing
in process would either miss lines or leave later tests writing to a closed file.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

_SCENARIO = """
import sys

import httpx
import respx
from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import make_summary_envelope
from tests.test_mcp import _mcp_call, _mcp_initialize

with respx.mock(base_url="https://onionoo.torproject.org") as upstream:
    route = upstream.get("/summary").mock(
        return_value=httpx.Response(int(sys.argv[1]), json=make_summary_envelope())
    )
    with TestClient(create_app()) as client:
        client.get("/v1/summary?limit=1", headers={"X-Request-ID": "rest-call"})
        # TestClient is itself httpx, so only the tool call can carry the search term here:
        # its arguments are in the request body, and any leak has to come from our side.
        session = _mcp_initialize(client)
        call = {"name": "get_summary", "arguments": {"search": "distinctive-search-term"}}
        _mcp_call(client, session, "tools/call", call)
    assert dict(route.calls.last.request.url.params)["search"] == "distinctive-search-term"
"""


@pytest.mark.parametrize("log_level", ["INFO", "DEBUG"])
@pytest.mark.parametrize("upstream_status", [200, 500])
def test_search_terms_stay_out_of_the_logs(log_level: str, upstream_status: int) -> None:
    result = subprocess.run(
        [sys.executable, "-c", _SCENARIO, str(upstream_status)],
        env={
            **os.environ,
            "LOG_LEVEL": log_level,
            "UPSTREAM_RETRY_ATTEMPTS": "0",
            "ONIONOO_BASE_URL": "https://onionoo.torproject.org",
        },
        capture_output=True,
        text=True,
        timeout=60,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "app.startup" in output  # the app's own log lines are in what we captured
    assert "distinctive-search-term" not in output
    if upstream_status == 500:
        assert "onionoo.upstream.http_error" in output
