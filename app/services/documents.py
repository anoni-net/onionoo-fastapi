"""What a `/v1/<method>` document looks like, shared by the REST routes and the MCP tools.

The REST routes and the low-level MCP tools (`get_summary`, `get_details`, ...) must
accept the same parameters, enforce the same limits, and return the same shape. The
rules live here so there is one copy of them.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from app.models.bandwidth import BandwidthResponse
from app.models.clients import ClientsResponse
from app.models.details import DetailsResponse
from app.models.summary import SummaryResponse
from app.models.uptime import UptimeResponse
from app.models.weights import WeightsResponse
from app.services.onionoo_client import OnionooClient, UpstreamResponse
from app.settings import settings

MODELS: dict[str, type[BaseModel]] = {
    "summary": SummaryResponse,
    "details": DetailsResponse,
    "bandwidth": BandwidthResponse,
    "weights": WeightsResponse,
    "clients": ClientsResponse,
    "uptime": UptimeResponse,
}


class ProjectionRequiredError(ValueError):
    """An untrimmed /details request asked for more documents than we will hold in memory."""


def apply_projection(
    method: str, params: dict[str, Any], *, fields: str | None, raw: bool
) -> tuple[dict[str, Any], bool]:
    """Add `fields` to the upstream params and decide whether to pass the body through raw.

    Raises ProjectionRequiredError when `/details` is asked for a large page without one.
    """
    if fields is not None:
        # On /details a projection returns only the requested keys, so the trimmed
        # relay/bridge objects can no longer satisfy `DetailsResponse` (nickname,
        # fingerprint, ... are required) and validating them would surface as a 500.
        # Pass them through verbatim instead, which is what `app.services.aggregate`
        # has always done internally.
        return {**params, "fields": fields}, raw or method == "details"
    if method == "details" and int(params["limit"]) > settings.max_limit_untrimmed:
        # `max_limit` is high enough to pull the whole corpus in one call, which is only
        # affordable alongside a projection: untrimmed `/details` at that scale is ~90 MB
        # of JSON per request, and the client caches the parsed body. Fail loudly with an
        # actionable message rather than letting an unbounded request exhaust memory.
        raise ProjectionRequiredError(
            f"limit above {settings.max_limit_untrimmed} requires a `fields=` projection "
            f"on /details (an untrimmed full-corpus document is ~90 MB). Pass the columns "
            f"you need, e.g. fields=fingerprint,nickname,flags."
        )
    return params, raw


def build_document[ModelT: BaseModel](model: type[ModelT], upstream: UpstreamResponse) -> ModelT:
    """Validate an upstream body, with the proxy `_meta` block injected.

    `_meta` lets clients see cache age and the upstream Last-Modified marker without an
    extra round-trip.
    """
    enriched = dict(upstream.json_body or {})
    enriched["_meta"] = {
        "cache_age_seconds": round(upstream.cache_age_seconds, 3),
        "upstream_last_modified": upstream.headers.get("last-modified"),
    }
    return model.model_validate(enriched)


async def fetch_document(
    client: OnionooClient,
    method: str,
    params: dict[str, Any],
    *,
    fields: str | None = None,
    raw: bool = False,
) -> dict[str, Any]:
    """Return the JSON object `GET /v1/<method>` would respond with, as a dict."""
    params, raw = apply_projection(method, params, fields=fields, raw=raw)
    upstream = await client.get(method=method, params=params, if_modified_since=None)
    if upstream.json_body is None:
        raise RuntimeError("Upstream did not return JSON")
    if raw:
        return upstream.json_body
    return build_document(MODELS[method], upstream).model_dump(mode="json", by_alias=True)
