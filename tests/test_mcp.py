"""End-to-end test of the MCP server mounted at /mcp.

We speak Streamable HTTP JSON-RPC (MCP 2025-06-18) directly against the FastAPI
TestClient: initialize → notifications/initialized → tools/list → tools/call.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from app.main import create_app
from app.mcp_server import build_server
from app.services.onionoo_client import OnionooClient
from app.settings import settings
from tests.conftest import make_summary_envelope, relay

MCP_ACCEPT = "application/json, text/event-stream"


def _mcp_initialize(client: TestClient) -> str:
    r = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "0"},
            },
        },
        headers={"Accept": MCP_ACCEPT},
    )
    r.raise_for_status()
    session_id = r.headers["mcp-session-id"]

    # Spec requires notifications/initialized after the handshake.
    client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
        headers={"Accept": MCP_ACCEPT, "mcp-session-id": session_id},
    )
    return session_id


def _mcp_call(client: TestClient, session_id: str, method: str, params: dict[str, Any]) -> Any:
    r = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 2, "method": method, "params": params},
        headers={"Accept": MCP_ACCEPT, "mcp-session-id": session_id},
    )
    r.raise_for_status()
    # Response may be JSON or SSE depending on content negotiation.
    ct = r.headers.get("content-type", "")
    if "text/event-stream" in ct:
        # Parse single-event SSE: lines starting with "data: " concatenated.
        payload_lines = [
            line.removeprefix("data: ") for line in r.text.splitlines() if line.startswith("data: ")
        ]
        return json.loads("".join(payload_lines))
    return r.json()


def test_mcp_tools_list_exposes_six_onionoo_tools(
    app_client: TestClient,
    respx_mock: respx.MockRouter,  # noqa: ARG001
) -> None:
    """All six Onionoo endpoints should be discoverable as MCP tools with clean names."""
    session = _mcp_initialize(app_client)
    resp = _mcp_call(app_client, session, "tools/list", {})

    tool_names = {t["name"] for t in resp["result"]["tools"]}
    assert {
        "get_summary",
        "get_details",
        "get_bandwidth",
        "get_weights",
        "get_clients",
        "get_uptime",
    } <= tool_names

    # Each tool must carry a non-trivial description for LLM tool selection.
    for tool in resp["result"]["tools"]:
        if tool["name"].startswith("get_"):
            assert len(tool.get("description", "")) > 50, f"{tool['name']} has a thin description"


def test_mcp_call_get_summary_routes_through_to_upstream(
    app_client: TestClient,
    respx_mock: respx.MockRouter,
) -> None:
    """tools/call get_summary should hit the upstream (mocked) and return relays."""
    relays = [relay(n="moria1", f="9695DFC35FFEB861329B9F1AB04C46397020CE31")]
    upstream = respx_mock.get("/summary").mock(
        return_value=httpx.Response(200, json=make_summary_envelope(relays=relays))
    )

    session = _mcp_initialize(app_client)
    resp = _mcp_call(
        app_client,
        session,
        "tools/call",
        {"name": "get_summary", "arguments": {"limit": 1, "type": "relay"}},
    )

    assert upstream.called
    assert "result" in resp
    # The tool response should expose the upstream payload (semantic-keyed).
    result = resp["result"]
    text_blocks = [c.get("text", "") for c in result.get("content", []) if c.get("type") == "text"]
    payload = "\n".join(text_blocks) or str(result)
    assert "moria1" in payload
    assert "9695DFC35FFEB861329B9F1AB04C46397020CE31" in payload


# Names the hosted endpoint served before both transports shared one server.
HOSTED_BEFORE_MERGE = {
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
TASK_TOOLS = {
    "find_relay",
    "get_relay_health",
    "top_relays_by_bandwidth",
    "compare_relays",
    "country_summary",
    "aggregate_relays",
}


def _result_json(resp: dict[str, Any]) -> Any:
    result = resp["result"]
    assert result["isError"] is False, result
    # Sending structuredContent too would double every payload.
    assert "structuredContent" not in result
    return json.loads(result["content"][0]["text"])


async def test_http_and_stdio_advertise_the_same_tools(app_client: TestClient) -> None:
    """Both transports are built by build_server(), so names, schemas and docs all match."""
    session = _mcp_initialize(app_client)
    over_http = _mcp_call(app_client, session, "tools/list", {})["result"]["tools"]

    client = OnionooClient()
    try:
        in_process = [
            t.model_dump(mode="json", by_alias=True, exclude_none=True)
            for t in await build_server(client).list_tools()
        ]
    finally:
        await client.aclose()

    assert over_http == in_process
    assert {t["name"] for t in over_http} == TASK_TOOLS | HOSTED_BEFORE_MERGE


@pytest.mark.parametrize("path", ["/mcp", "/mcp/"])
def test_mcp_endpoint_accepts_the_public_host_without_redirecting(
    app_client: TestClient, path: str
) -> None:
    """FastMCP's default only accepts localhost and answers 421 to every other Host.

    `/mcp/` used to be redirected to an http:// URL behind the TLS proxy.
    """
    r = app_client.post(
        path,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "0"},
            },
        },
        headers={
            "Accept": MCP_ACCEPT,
            "Host": "onionoo.anoni.net",
            "Origin": "https://claude.ai",
        },
        follow_redirects=False,
    )
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/json")
    assert r.headers["mcp-session-id"]


def test_task_tool_works_over_http_and_shares_the_rest_cache(
    app_client: TestClient, respx_mock: respx.MockRouter
) -> None:
    upstream = respx_mock.get("/summary").mock(
        return_value=httpx.Response(200, json=make_summary_envelope())
    )
    respx_mock.get("/details").mock(
        return_value=httpx.Response(
            200,
            json={
                **make_summary_envelope(),
                "relays": [{"nickname": "moria1", "fingerprint": "A" * 40, "running": True}],
            },
        )
    )
    session = _mcp_initialize(app_client)
    found = _result_json(
        _mcp_call(
            app_client,
            session,
            "tools/call",
            {"name": "find_relay", "arguments": {"query": "moria"}},
        )
    )
    assert found["relays"][0]["nickname"] == "moria1"

    assert app_client.get("/v1/summary", params={"limit": 7}).status_code == 200
    _result_json(
        _mcp_call(
            app_client, session, "tools/call", {"name": "get_summary", "arguments": {"limit": 7}}
        )
    )
    assert upstream.call_count == 1


@pytest.mark.parametrize(
    "arguments",
    [
        {"limit": 1, "type": "relay"},
        {"as": "AS3", "running": True, "first_seen_since": "2026-01-02", "offset": 3},
        {"raw": True},
        {"fields": "n,f"},
    ],
)
def test_low_level_tool_matches_its_rest_route(
    app_client: TestClient, respx_mock: respx.MockRouter, arguments: dict[str, Any]
) -> None:
    """Same upstream query and same JSON as GET /v1/summary, including the `as` alias."""
    upstream = respx_mock.get("/summary").mock(
        return_value=httpx.Response(
            200, json=make_summary_envelope(relays=[relay(n="moria1", f="A" * 40)])
        )
    )
    session = _mcp_initialize(app_client)
    via_tool = _result_json(
        _mcp_call(
            app_client, session, "tools/call", {"name": "get_summary", "arguments": arguments}
        )
    )
    tool_query = dict(upstream.calls.last.request.url.params)

    app_client.app.state.onionoo._cache.clear()  # type: ignore[attr-defined]
    via_rest = app_client.get("/v1/summary", params=arguments).json()
    assert dict(upstream.calls.last.request.url.params) == tool_query
    for doc in (via_tool, via_rest):
        doc.get("_meta", {}).pop("cache_age_seconds", None)
    assert via_tool == via_rest


def test_get_details_tool_refuses_a_large_page_without_fields(
    app_client: TestClient, respx_mock: respx.MockRouter
) -> None:
    """The ~90 MB guard on /v1/details has to hold for the tool as well."""
    upstream = respx_mock.get("/details").mock(
        return_value=httpx.Response(200, json=make_summary_envelope())
    )
    session = _mcp_initialize(app_client)
    limit = settings.max_limit_untrimmed + 1
    refused = _mcp_call(
        app_client, session, "tools/call", {"name": "get_details", "arguments": {"limit": limit}}
    )["result"]
    assert refused["isError"] is True
    assert "fields=" in refused["content"][0]["text"]
    assert not upstream.called

    _result_json(
        _mcp_call(
            app_client,
            session,
            "tools/call",
            {"name": "get_details", "arguments": {"limit": limit, "fields": "nickname"}},
        )
    )
    assert upstream.called


@pytest.mark.parametrize(
    ("old_name", "group_by"),
    [("aggregate_countries", "countries"), ("aggregate_as", "as"), ("aggregate_flags", "flags")],
)
def test_deprecated_aggregate_names_match_aggregate_relays(
    app_client: TestClient, respx_mock: respx.MockRouter, old_name: str, group_by: str
) -> None:
    respx_mock.get("/details").mock(
        return_value=httpx.Response(
            200,
            json={
                **make_summary_envelope(),
                "relays": [{"country": "us", "as": "AS3", "flags": ["Exit"]}],
            },
        )
    )
    session = _mcp_initialize(app_client)
    old = _mcp_call(app_client, session, "tools/call", {"name": old_name, "arguments": {}})
    new = _mcp_call(
        app_client,
        session,
        "tools/call",
        {"name": "aggregate_relays", "arguments": {"group_by": group_by}},
    )
    assert _result_json(old) == _result_json(new)
    assert _result_json(old)["buckets"]


def test_app_lifespan_can_be_entered_again(respx_mock: respx.MockRouter) -> None:  # noqa: ARG001
    """An MCP session manager only runs once, so each lifespan needs its own."""
    app = create_app()
    for _ in range(2):
        with TestClient(app) as client:
            assert _mcp_initialize(client)
