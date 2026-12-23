"""The MCP server behind both transports: Streamable HTTP (`/mcp`) and stdio.

`build_server()` registers every tool once, so the two transports always advertise the
same list. `app/main.py` runs it over HTTP with the client the REST routes use, which
means both share one upstream cache; `app/mcp_stdio.py` runs it over stdio.

Tool parameters and responses are an interface: people have connected AI assistants to
the hosted endpoint, and those clients call tools by name. The low-level tools take the
same parameters and return the same JSON as the matching `/v1/*` route.
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field

from app import __version__
from app.mcp_tools import (
    aggregate_relays,
    compare_relays,
    country_summary,
    find_relay,
    get_relay_health,
    top_relays_by_bandwidth,
)
from app.observability import MCP_TOOL_CALLS
from app.routers import bandwidth, clients, details, summary, uptime, weights
from app.routers.params import common_query_params, fields_query
from app.services.aggregate import GroupBy, aggregate_details
from app.services.documents import fetch_document
from app.services.onionoo_client import OnionooClient

SERVER_NAME = "Onionoo MCP"
UNKNOWN_TOOL = "unknown"
OUTCOMES = ("ok", "error")

_INSTRUCTIONS = """\
This server wraps the Tor Onionoo API. Use the high-level tools first:
- `find_relay` for free-form discovery
- `get_relay_health` for a single relay's status snapshot
- `top_relays_by_bandwidth` for ranking
- `compare_relays` for side-by-side
- `country_summary` for one country
- `aggregate_relays` for the whole network grouped by country, AS, or flag

Drop down to the low-level tools (get_summary, get_details, get_bandwidth, get_weights,
get_clients, get_uptime) when you need full Onionoo documents or filters that aren't
covered above.
"""

# The low-level tools and the route each one mirrors.
_DOCUMENT_ROUTERS = {
    "summary": summary.router,
    "details": details.router,
    "bandwidth": bandwidth.router,
    "weights": weights.router,
    "clients": clients.router,
    "uptime": uptime.router,
}


class CountingFastMCP(FastMCP):
    """FastMCP that counts tool calls, labelled only by tool name and outcome.

    Counting happens in `call_tool` rather than around each tool function, because calls
    to unknown tools and calls with invalid arguments never reach a tool function. Names
    outside the advertised list collapse to "unknown" so a client cannot grow the labels.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._advertised: set[str] = set()
        super().__init__(*args, **kwargs)
        self._precreate_series(UNKNOWN_TOOL)

    @staticmethod
    def _precreate_series(tool: str) -> None:
        # So "never called" shows up as 0 rather than as a missing series.
        for outcome in OUTCOMES:
            MCP_TOOL_CALLS.labels(tool=tool, outcome=outcome)

    def add_tool(self, fn: Any, name: str | None = None, **kwargs: Any) -> None:
        # A plain dict annotation carries no useful output schema, and structured output
        # would send every response twice (once as text, once as structuredContent).
        kwargs["structured_output"] = False
        super().add_tool(fn, name=name, **kwargs)
        advertised = name or fn.__name__
        self._advertised.add(advertised)
        self._precreate_series(advertised)

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        tool = name if name in self._advertised else UNKNOWN_TOOL
        try:
            result = await super().call_tool(name, arguments)
        except Exception:
            MCP_TOOL_CALLS.labels(tool=tool, outcome="error").inc()
            raise
        MCP_TOOL_CALLS.labels(tool=tool, outcome="ok").inc()
        return result


def _document_tool(client: OnionooClient, method: str) -> Callable[..., Awaitable[dict[str, Any]]]:
    """Build the tool for one Onionoo document, taking the `/v1/<method>` query parameters.

    The parameters come from the signatures the REST routes depend on, so names, bounds
    and descriptions are defined once. `as` is a Python keyword: its parameter is `as_`
    with an alias, and FastMCP passes arguments by alias.
    """

    async def call(**arguments: Any) -> dict[str, Any]:
        fields = arguments.pop("fields")
        raw = arguments.pop("raw")
        arguments["as_"] = arguments.pop("as")
        params = common_query_params(**arguments)
        return await fetch_document(client, method, params, fields=fields, raw=raw)

    common = inspect.signature(common_query_params, eval_str=True).parameters
    projection = inspect.signature(fields_query, eval_str=True).parameters
    raw = inspect.Parameter(
        "raw",
        inspect.Parameter.KEYWORD_ONLY,
        default=False,
        annotation=Annotated[
            bool, Field(description="Return raw upstream JSON without Pydantic re-validation.")
        ],
    )
    call.__signature__ = inspect.Signature(  # type: ignore[attr-defined]
        [
            *(
                p.replace(kind=inspect.Parameter.KEYWORD_ONLY)
                for p in [*common.values(), *projection.values()]
            ),
            raw,
        ],
        return_annotation=dict[str, Any],
    )
    return call


def _route_description(method: str) -> str:
    """The summary and description of the `/v1/<method>` route, reused for its tool."""
    for route in _DOCUMENT_ROUTERS[method].routes:
        if getattr(route, "operation_id", None) == f"get_{method}":
            return f"{route.summary}\n\n{route.description}"  # type: ignore[attr-defined]
    raise LookupError(f"no route with operation_id get_{method}")


def build_server(client: OnionooClient) -> FastMCP:
    """Build (but do not run) the MCP server on top of an existing OnionooClient.

    The caller owns the client and closes it.
    """
    server = CountingFastMCP(
        SERVER_NAME,
        instructions=_INSTRUCTIONS,
        # One JSON object per request. The SSE framing FastMCP defaults to buys nothing
        # here (no tool streams), and clients of the hosted endpoint already read JSON.
        json_response=True,
        # FastMCP turns DNS rebinding protection on by default and then accepts only
        # localhost in the Host header, which answers 421 to every hosted request. The
        # protection is for servers that trust their network position; this one serves
        # public read-only data without credentials, to any Host.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    # FastMCP has no version argument and would report the version of the mcp package.
    server._mcp_server.version = __version__

    # --- High-level tools ----------------------------------------------------

    @server.tool(
        name="find_relay",
        description=(
            "Find Tor relays or bridges by free-form query. Auto-detects whether the "
            "query is a 40-hex fingerprint (uses lookup), an AS number like 'AS3' "
            "(uses as filter), an IP address (uses search), or otherwise a "
            "nickname/substring (uses search). Returns a compact list with nickname, "
            "fingerprint, country, AS, flags, and addresses."
        ),
    )
    async def _find_relay(query: str, limit: int = 10) -> dict[str, Any]:
        return await find_relay(client, query, limit=limit)

    @server.tool(
        name="get_relay_health",
        description=(
            "Snapshot the health of one relay: details (flags, country, AS, version, "
            "advertised bandwidth) plus the available uptime and bandwidth history "
            "periods. Requires a 40-hex relay fingerprint."
        ),
    )
    async def _get_relay_health(fingerprint: str) -> dict[str, Any]:
        return await get_relay_health(client, fingerprint)

    @server.tool(
        name="top_relays_by_bandwidth",
        description=(
            "List the top N running relays sorted by consensus weight. Optional "
            "filters: country (two-letter code), flag (e.g. Exit, Guard, Fast). "
            "Returns minimal fields suitable for ranking."
        ),
    )
    async def _top_relays_by_bandwidth(
        country: str | None = None,
        flag: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        return await top_relays_by_bandwidth(client, country=country, flag=flag, limit=limit)

    @server.tool(
        name="compare_relays",
        description=(
            "Compare several relays side-by-side by fetching their details in parallel. "
            "Pass a list of 40-hex fingerprints. Missing relays are reported with "
            "found=False rather than silently dropped."
        ),
    )
    async def _compare_relays(fingerprints: list[str]) -> dict[str, Any]:
        return await compare_relays(client, fingerprints)

    @server.tool(
        name="country_summary",
        description=(
            "Aggregate stats for running relays in one country: total count, "
            "total advertised bandwidth, total consensus weight, and a flag "
            "distribution histogram. Country is a two-letter ISO code."
        ),
    )
    async def _country_summary(country: str) -> dict[str, Any]:
        return await country_summary(client, country)

    @server.tool(
        name="aggregate_relays",
        description=(
            "Group all running Tor relays by country, AS, or flag. Returns "
            "buckets sorted by relay count (desc) with totals for advertised "
            "bandwidth and consensus weight. Use group_by='flags' to discover "
            "which roles dominate (Guard/Exit/Fast) — note a relay can belong "
            "to multiple flag buckets. Set top=N to keep only the largest N. "
            "The label set matches the REST endpoints /v1/aggregate/{countries,as,flags}."
        ),
    )
    async def _aggregate_relays(
        group_by: Literal["countries", "as", "flags"],
        running: bool = True,
        top: int | None = None,
    ) -> dict[str, Any]:
        return await aggregate_relays(client, group_by=group_by, running=running, top=top)

    # --- Low-level tools: same parameters and response as GET /v1/<method> ----

    for method in _DOCUMENT_ROUTERS:
        server.add_tool(
            _document_tool(client, method),
            name=f"get_{method}",
            description=_route_description(method),
        )

    # --- Deprecated names, kept for clients already connected to /mcp ---------

    _add_deprecated_aggregates(server, client)
    return server


_Running = Annotated[
    bool,
    Field(description="If true (default), only count relays the authorities see as running."),
]
_Top = Annotated[
    int | None,
    Field(ge=1, le=500, description="Optional: return only the top-N buckets by relay count."),
]


def _add_deprecated_aggregates(server: FastMCP, client: OnionooClient) -> None:
    """`aggregate_{countries,as,flags}`: superseded by `aggregate_relays(group_by=...)`."""

    def describe(group_by: str, what: str) -> str:
        return (
            f"Deprecated: use aggregate_relays with group_by='{group_by}' instead. Returns "
            f"running relays grouped by {what}, with the same response as aggregate_relays."
        )

    def with_top(group_by: GroupBy) -> Callable[..., Awaitable[dict[str, Any]]]:
        async def call(running: _Running = True, top: _Top = None) -> dict[str, Any]:
            return await aggregate_details(client, group_by=group_by, running=running, limit=top)

        return call

    async def flags(running: _Running = True) -> dict[str, Any]:
        return await aggregate_details(client, group_by="flag", running=running)

    server.add_tool(
        with_top("country"),
        name="aggregate_countries",
        description=describe("countries", "two-letter country code"),
    )
    server.add_tool(
        with_top("as"),
        name="aggregate_as",
        description=describe("as", "autonomous system number"),
    )
    server.add_tool(
        flags,
        name="aggregate_flags",
        description=describe("flags", "directory-authority flag"),
    )
