# onionoo-fastapi

FastAPI-based **semantic/OpenAPI proxy** for the Tor **Onionoo** API.

This is the service behind the anoni.net community's [Tor relay lookup for AI assistants](https://anoni.net/en/projects/onionoo-mcp/) (onionoo MCP; 正體中文：[AI 助理的 Tor 節點查詢](https://anoni.net/projects/onionoo-mcp/)), which lets journalists and civil-society groups ask an AI assistant about Tor relays in plain language. onionoo MCP is the code name; readers know it by those names.

- GitHub: <https://github.com/anoni-net/onionoo-fastapi>
- Upstream data source: <https://onionoo.torproject.org>
- This service **does not store Onionoo data**, it only forwards requests and transforms responses.
- Primary motivation: Onionoo has a solid spec, but **no OpenAPI**; this service provides a friendly schema **for tooling/AI agents**.

Reference spec: [Tor Metrics – Onionoo](https://metrics.torproject.org/onionoo.html)

## Hosted instance

- API base URL: `https://onionoo.anoni.net` (endpoints are under `/v1/*`; the root path itself returns 404)
- MCP endpoint: `https://onionoo.anoni.net/mcp`
- Swagger UI: `https://onionoo.anoni.net/docs`

## Releases

Tagged releases (`vX.Y.Z`) trigger two GitHub Actions workflows:

- `.github/workflows/release.yml` — builds the wheel/sdist and publishes to
  PyPI via Trusted Publishing. Register this workflow as a trusted publisher
  on the `onionoo-fastapi` PyPI project once before the first tag.
- `.github/workflows/docker.yml` — builds a multi-arch image and pushes to
  `ghcr.io/<owner>/onionoo-fastapi`. Uses the default `GITHUB_TOKEN`.

Cut a release with:

```bash
git tag -a vX.Y.Z -m "Release X.Y.Z"
git push origin vX.Y.Z
```

## License

MIT. See `LICENSE`.

## Requirements

- Python 3.13+
- [`uv`](https://docs.astral.sh/uv/)

## Install

```bash
git clone https://github.com/anoni-net/onionoo-fastapi
cd onionoo-fastapi
uv sync
```

Or if you already have the source:

```bash
cd onionoo-fastapi
uv sync
```

## Run

```bash
uv run uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

OpenAPI docs:

- Swagger UI: `http://localhost:8000/docs`
- OpenAPI JSON: `http://localhost:8000/openapi.json`

## Test

```bash
uv sync
uv run pytest
```

## Docker

Build and run with Docker Compose:

```bash
docker compose up -d --build
```

If port 8000 is already in use, override host port (example: 8001):

```bash
HOST_PORT=8001 docker compose up -d --build
```

Stop:

```bash
docker compose down
```

Configuration via environment variables (example):

```bash
LOG_FORMAT=console HOST_PORT=8001 docker compose up -d --build
```

`docker-compose.yml` passes through only `HOST_PORT`, `LOG_FORMAT`, `LOG_LEVEL`, `METRICS_ENABLED`, `CORS_ALLOW_ORIGINS`, `RATE_LIMIT_ENABLED` and `RATE_LIMIT_PER_MINUTE`. `ONIONOO_BASE_URL` is fixed in that file. To change it or any other setting, such as `MAX_LIMIT` or `CACHE_MAXSIZE`, edit the `environment` block.

## API

This service exposes semantic endpoints under `/v1/*`:

- `GET /v1/summary`
- `GET /v1/details`
- `GET /v1/bandwidth`
- `GET /v1/weights`
- `GET /v1/clients`
- `GET /v1/uptime`

Aggregate (server-side group-by, sorted by relay count):

- `GET /v1/aggregate/countries` — buckets by two-letter country code
- `GET /v1/aggregate/as` — buckets by autonomous system number
- `GET /v1/aggregate/flags` — buckets by directory-authority flag (a relay can fall into multiple flag buckets)

Plus:

- `GET /healthz` — static liveness
- `GET /healthz/ready` — verifies upstream reachability (cached)
- `GET /metrics` — Prometheus format

### Example requests

```bash
# Summary (semantic keys; upstream short keys are transformed)
curl -s 'http://localhost:8000/v1/summary?limit=1' | jq .

# Details (supports Onionoo query parameters + details-only `fields`)
curl -s 'http://localhost:8000/v1/details?limit=1&search=moria&fields=nickname,fingerprint' | jq .

# Bandwidth
curl -s 'http://localhost:8000/v1/bandwidth?limit=1&search=moria' | jq .

# Weights (relays only)
curl -s 'http://localhost:8000/v1/weights?limit=1&search=moria' | jq .

# Clients (bridges only)
curl -s 'http://localhost:8000/v1/clients?limit=1' | jq .

# Uptime
curl -s 'http://localhost:8000/v1/uptime?limit=1&search=moria' | jq .
```

### Semantic field mapping notes

- `/v1/summary` transforms Onionoo short keys:
  - relay: `n,f,a,r` → `nickname,fingerprint,addresses,running`
  - bridge: `n,h,r` → `nickname,hashed_fingerprint,running`
- For some bridge documents (`/bandwidth`, `/clients`, `/uptime`), Onionoo uses the key name `fingerprint` even though the value is a **hashed fingerprint**; this API exposes that as `hashed_fingerprint`.

### Caching / 304 behavior

If the client includes `If-Modified-Since`, it will be forwarded upstream. If Onionoo replies with `304`, this service will reply `304` too.

### Configuration

Upstream / cache:

- `ONIONOO_BASE_URL` (default: `https://onionoo.torproject.org`)
- `ONIONOO_TIMEOUT_SECONDS` (default: `30`)
- `DEFAULT_LIMIT` (default: `100`)
- `MAX_LIMIT` (default: `20000`) — high enough to pull the whole corpus in one call
- `MAX_LIMIT_UNTRIMMED` (default: `200`) — above this, `/v1/details` requires a `fields=` projection and returns 422 without one. An untrimmed full-corpus details document is ~90 MB.
- `USER_AGENT`
- `CACHE_MAXSIZE` (default: `128`)
- `CACHE_DEFAULT_TTL_SECONDS` (default: `300`)
- `UPSTREAM_RETRY_ATTEMPTS` (default: `2`)

Observability / production hardening:

- `LOG_LEVEL` (default: `INFO`)
- `LOG_FORMAT` (`json` or `console`, default `json`)

  The app does not log query parameters: upstream request URLs are left out at every level, and MCP tool arguments travel in the request body. uvicorn's own access log still records the path and query string of `/v1/*` requests; start uvicorn with `--no-access-log` to drop it.
- `METRICS_ENABLED` (default: `true`) — exposes `/metrics` in Prometheus format
- `CORS_ALLOW_ORIGINS` — comma-separated allowlist of browser origins. Set it to an empty string to disable CORS. Defaults and behavior below. (Renamed in 1.2.0; the old `CORS_ALLOWED_ORIGINS` still works and logs a deprecation warning.)
- `RATE_LIMIT_ENABLED` (default: `false`)
- `RATE_LIMIT_PER_MINUTE` (default: `120`)
- `HEALTHZ_READY_CACHE_SECONDS` (default: `30`)

### CORS

Browser front ends can call this service directly, which is what the relay globe on the docs site does when a reader asks it for fresh data. `CORS_ALLOW_ORIGINS` is a comma-separated allowlist:

```bash
CORS_ALLOW_ORIGINS="https://anoni.net,https://staging.example.com"
CORS_ALLOW_ORIGINS=""   # no CORS headers at all
```

The allowlist is enumerated rather than set to `*` because widening it later is easier than narrowing it. Everything served here is public read-only Onionoo data, so the list is about who gets to spend this instance's upstream request budget.

The default covers where the docs site is served from, plus the two addresses `mkdocs serve` binds to:

| Origin | What it is |
|---|---|
| `https://anoni.net` | docs site on clearnet. The docs live under a path (`/docs/`), so the origin is the bare apex. |
| `http://docs.anoninetru5tflukgfaehun7q6khowgmymcff3gtk5oyesqazhmfxtyd.onion` | docs site on the onion mirror. Plain `http` is normal for an onion service. |
| `http://127.0.0.1:8000`, `http://localhost:8000` | local `mkdocs serve`. Browsers treat the two spellings as different origins, so both are listed. |

The clearnet and onion entries are not symmetric on purpose: clearnet is path-based under the apex, while the onion mirror is a subdomain of the onion key and therefore a separate origin. **If you self-host, replace this list with your own origins.** The default names our sites because that is what the hosted instance serves.

A reader on the onion mirror who triggers a live refresh makes a **clearnet** request to `onionoo.anoni.net`, which leaves the Tor network through an exit node. Tor still hides their address from us, but the request is not onion-to-onion.

What the middleware sends:

- `Access-Control-Allow-Origin` mirrors the request origin when it is on the list, and is absent otherwise.
- `Access-Control-Allow-Methods: GET, OPTIONS`. Every REST route is read-only and uses GET. The `/mcp` endpoint also takes POST and DELETE, so an MCP client running in a browser on another origin is blocked by CORS.
- `Access-Control-Allow-Credentials` is never sent. No route reads cookies or `Authorization`, so browsers should not attach ambient credentials to these calls.
- `Access-Control-Expose-Headers: X-Request-ID, Last-Modified`, so JavaScript can read the correlation id and the upstream publish time.
- `Vary: Origin` on **every** response. Starlette's CORSMiddleware only adds it on the branch where an allowed origin was present, which means a response fetched without an `Origin` header (a crawler, an uptime check, a curl) is cacheable under the same key as a browser fetch. Behind a shared cache such as Cloudflare that lets a stored copy with no `Access-Control-Allow-Origin` be replayed to a browser, where it fails. `VaryOriginMiddleware` fills the header in whenever CORS leaves it out.

The `CORS_ALLOWED_ORIGINS` name from 1.0.0 is still accepted so upgrading does not silently drop a self-hosted allowlist. `Settings` ignores unknown environment variables, so without the alias the old name would be swallowed without a word and the only symptom would be a browser-side CORS failure with nothing in the service log. Startup logs a deprecation warning when the old name is what supplied the value.

### Resource sizing

A single-worker container (the default `uvicorn` CMD in the Dockerfile) measured on Alpine 3.23 / Python 3.14 / aarch64 against the real Onionoo upstream:

| Phase | RSS | Notes |
|---|---:|---|
| **Idle** (just after start) | ~75 MiB | Python + FastAPI + Pydantic + httpx + mcp + structlog + Prometheus instrumentator loaded; cache empty. |
| **Typical agent traffic** | ~90 MiB | After ~15 mixed `/v1/*` calls (details + aggregates), only a handful of distinct upstream payloads cached. |
| **Cache near saturation** | ~180 MiB | After 200 distinct `/v1/details` queries with `fields=` projection; cache holds ~200 entries. |

From these measurements, each cached entry costs **~0.5 MiB on average** when callers use the `fields=` projection. With the default `CACHE_MAXSIZE=128` that yields a **~64 MiB upper bound** under realistic agent traffic.

Entries hold the parsed upstream body, so a few large documents dominate the resident set. `MAX_LIMIT_UNTRIMMED` is what keeps any single entry small: it forces high-limit `/v1/details` callers into a `fields=` projection, so the multi-hundred-MiB caches that unfiltered full-corpus responses would produce stay out of reach. Raise `CACHE_MAXSIZE` only after checking the payload sizes your deployment actually sees.

Suggested memory limits for `docker run --memory` / Kubernetes requests:

| Deployment shape | Memory request | Memory limit |
|---|---:|---:|
| Personal / single-agent test | 128 MiB | 256 MiB |
| Hosted instance, mostly cached requests | 256 MiB | 512 MiB |
| Public instance, agents may issue unfiltered `/details` | 512 MiB | 1–2 GiB |

CPU is light — a single worker handles 10s of QPS comfortably; scale with replicas if you need more throughput. (`uvicorn ... --workers N` is also an option, but each worker keeps its own in-memory cache; horizontal scaling via separate containers is usually a better fit.)

### Health checks

- `GET /healthz` — static liveness probe, never hits upstream.
- `GET /healthz/ready` — pings Onionoo (`summary?limit=1`); 200 when reachable, 503 otherwise. Result is cached for `HEALTHZ_READY_CACHE_SECONDS`.

### Request tracing

Every request is assigned an `X-Request-ID`. Clients may supply one to correlate across systems; the same value is echoed back on the response and bound into every log record produced during the request.

### Metrics

`/metrics` exposes Prometheus-format counters / histograms, including:

- `onionoo_cache_hits_total`, `onionoo_cache_misses_total`
- `onionoo_upstream_seconds{method=...}` (histogram)
- `onionoo_upstream_errors_total{method=..., status=...}`
- `onionoo_mcp_tool_calls_total{tool=..., outcome="ok"|"error"}` — tool calls on the Streamable HTTP `/mcp` endpoint. The request metrics see every tool call as one more `POST /mcp`; this counter is how you tell which tool was called. Calls rejected for invalid arguments count as `error`. It records the tool name and the outcome only: no arguments, session ids, client names or addresses. Names outside the advertised tool list are counted as `tool="unknown"`. The stdio server runs on the user's own machine and is not counted.
- Standard `http_request_duration_seconds` from the FastAPI instrumentator

### Raw passthrough

For large payloads (`/v1/details`), pass `?raw=true` to skip Pydantic re-validation and forward the upstream JSON verbatim. Trade-off: raw mode does **not** apply semantic key remapping (e.g. on `/v1/summary` you'll see `n,f,a,r` rather than `nickname,fingerprint,addresses,running`) and **no `_meta` block is injected**.

### Response metadata (`_meta`)

Non-raw responses on the document endpoints (`/v1/summary`, `/v1/details`, `/v1/bandwidth`, `/v1/weights`, `/v1/clients`, `/v1/uptime`) include a proxy-injected `_meta` block at the top of the envelope. `/v1/aggregate/*` responses and `/v1/details` requests with `fields=` do not have it:

```json
{
  "_meta": {
    "cache_age_seconds": 12.345,
    "upstream_last_modified": "Thu, 15 May 2026 12:00:00 GMT"
  },
  "version": "9.0",
  ...
}
```

`cache_age_seconds = 0.0` means the response was just fetched from Onionoo. A non-zero value means the proxy served it from its in-memory cache.

### Trimming payloads with `fields=`

`?fields=a,b,c` takes effect on `/v1/details` only, where Onionoo applies the projection upstream and the response is passed through as raw upstream JSON without `_meta`. The other document endpoints accept the parameter and ignore it. Using it on large queries can shrink LLM input by an order of magnitude.

## Use as an MCP server

This project ships an [MCP](https://modelcontextprotocol.io) server with two
transports — pick whichever fits your client. Both serve the same tools.

### Tools

**Task-oriented (recommended for agents)**

- `find_relay(query, limit)` — free-form lookup; auto-detects fingerprint, AS, IP, or nickname
- `get_relay_health(fingerprint)` — composite snapshot (details + uptime + bandwidth)
- `top_relays_by_bandwidth(country?, flag?, limit)` — top-N by consensus weight
- `compare_relays(fingerprints)` — parallel side-by-side details
- `country_summary(country)` — running relay count, total bandwidth, flag distribution
- `aggregate_relays(group_by="countries"|"as"|"flags", running=True, top=N)` — server-side group-by, sorted by relay count

**Low-level (one per Onionoo document)**

- `get_summary`, `get_details`, `get_bandwidth`, `get_weights`, `get_clients`,
  `get_uptime` — each takes the same parameters as the matching `/v1/*` route
  (`search`, `lookup`, `country`, `as`, `flag`, `limit`, `fields`, …) and returns
  the same JSON.

**Deprecated**

- `aggregate_countries`, `aggregate_as`, `aggregate_flags` — use `aggregate_relays`
  instead. Kept for clients already connected to the hosted endpoint.

> Upgrading from 1.x over stdio: `onionoo_summary` … `onionoo_uptime` are now
> `get_summary` … `get_uptime`. Pass parameters directly (`{"limit": 1}`) instead of
> inside a `params` dict, and read the document itself instead of
> `{"status_code": …, "body": …}`. As on `/v1/*`, `limit` defaults to 100.

### Streamable HTTP transport (recommended for hosted use)

Run the FastAPI app — `/mcp` is available automatically, and shares its upstream
cache with `/v1/*`. The endpoint accepts any `Host` header: it serves public
read-only data without credentials. With `RATE_LIMIT_ENABLED=true`, each request
to `/mcp` counts against the caller's per-IP budget.

Inspect with MCP Inspector:

```bash
npx @modelcontextprotocol/inspector
# Transport: Streamable HTTP
# URL: http://localhost:8000/mcp
```

Claude Desktop / Cursor:

```json
{
  "mcpServers": {
    "onionoo": {
      "type": "http",
      "url": "https://onionoo.anoni.net/mcp"
    }
  }
}
```

### stdio transport (recommended for local agents)

`uv sync` installs an `onionoo-mcp` console script:

```bash
onionoo-mcp
```

Claude Desktop / Cursor:

```json
{
  "mcpServers": {
    "onionoo": {
      "command": "uvx",
      "args": ["--from", "/path/to/onionoo-fastapi", "onionoo-mcp"]
    }
  }
}
```

Or, if the repo is checked out and you have `uv`:

```json
{
  "mcpServers": {
    "onionoo": {
      "command": "uv",
      "args": ["--directory", "/path/to/onionoo-fastapi", "run", "onionoo-mcp"]
    }
  }
}
```

