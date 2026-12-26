# FluxGate

**A Distributed API Gateway and Rate Limiter**

FluxGate is a Python-based reverse-proxy API gateway built with FastAPI, HTTPX, and Redis. It authenticates incoming requests using hashed API keys or RS256 JWTs, enforces route-level permissions, applies atomic sliding-window rate limits shared across multiple gateway replicas via Redis Lua scripts, isolates failing upstreams with per-upstream circuit breakers, and exposes structured JSON logs, health/readiness probes, and Prometheus metrics.

---

## Engineering Problem

When multiple backend services sit behind horizontally scaled API gateways, several failure modes need to be handled consistently at the ingress boundary:

- Unauthenticated or unauthorized requests reaching internal services.
- Client-supplied identity or proxy headers (`X-Client-ID`, `X-Permissions`, `X-Forwarded-*`, `Forwarded`, `X-Real-IP`) spoofing upstream trust boundaries.
- In-memory per-instance rate limiters drifting out of sync across multiple gateway replicas.
- Slow or failing upstreams exhausting connection pools or cascading across unrelated routes.
- Unbounded payloads, nested percent-encoded path traversals, or verbose proxy logs causing resource exhaustion or credential leakage.

FluxGate addresses these concerns with a compact, explicit, fail-closed request pipeline.

---

## Core Features

| Area | Implementation |
| --- | --- |
| Reverse proxy | Shared `httpx.AsyncClient` with explicit connect/read/write/pool timeouts, connection limits, `follow_redirects=False`, and header filtering |
| Authentication | SHA-256-hashed API keys (`hmac.compare_digest`, revocation, thread-safe reload) and RS256 JWT verification (`iss`, `aud`, `exp`, `iat`, `sub`, `client_id`, `permissions`) |
| Authorization | Route-level permission checks from trusted server-side assignments or verified JWT claims; forged identity headers ignored and stripped |
| Distributed rate limiting | Atomic Redis Lua sliding-window log (`sliding_window.lua`) using Redis server `TIME`, failing closed with `503` |
| Resilience | Per-upstream `CLOSED`/`OPEN`/`HALF_OPEN` circuit breaker with single recovery probe and cancellation-safe cleanup |
| Input & header hardening | Iterative URL-decode path validation (up to 10 passes), streaming body-size caps (`413`/`502`), full `X-Forwarded-*` stripping, authoritative security headers |
| Observability | Allowlisted JSON logs, validated `X-Request-ID` propagation, `/health`, Redis-checked `/ready`, Prometheus `/metrics/` (local default) |
| Deployment & CI | Multi-stage non-root `Dockerfile`, authenticated Docker Compose stack with multi-replica scaling, GitHub Actions CI workflow |

---

## Technology Stack

- **Runtime & Web:** Python 3.12, FastAPI, Starlette, Uvicorn
- **HTTP Client:** HTTPX (async reverse proxy and load tester)
- **Shared State:** Redis 7.4 (async `redis-py` + Lua script)
- **Auth & Config:** PyJWT (`crypto`), Pydantic v2, PyYAML
- **Observability:** Python `logging` (JSON formatter), `prometheus-client`
- **Testing & Quality:** Pytest, `pytest-asyncio`, Ruff
- **Packaging & CI:** Docker, Docker Compose, GitHub Actions

---

## Architecture

```mermaid
flowchart LR
    C["Client"] --> GW1["FluxGate Replica 1 (host :8080 -> container :8000)"]
    C --> GW2["FluxGate Replica 2 (host :8081 -> container :8000)"]

    GW1 --> R[("Redis 7.4 (requirepass, Lua Sliding Window)")]
    GW2 --> R

    GW1 --> UA["upstream-auth (:8001)"]
    GW1 --> UB["upstream-billing (:8002)"]
    GW1 --> UP["upstream-products (:8003)"]

    GW2 --> UA
    GW2 --> UB
    GW2 --> UP
```

- **Stateless gateway replicas:** Authentication checks, routing, authorization, and header filtering execute identically on every replica.
- **Shared rate-limit state:** Replicas execute the same Lua script against Redis server time so client quotas stay consistent across instances.
- **Network isolation (Compose):** Redis binds only to host loopback (`127.0.0.1:${REDIS_PORT:-6379}:6379`) and requires `REDIS_PASSWORD`; E2E mock upstreams run solely on the internal `fluxgate-net` bridge network with no published host ports.

---

## Request Lifecycle

Every request passes through `RequestLoggingMiddleware` (`app/observability/middleware.py`). Requests targeting `/api/{path:path}` traverse the full gateway pipeline (`app/api/gateway.py`):

1. **Middleware ingress:** Accepts `X-Request-ID` only if it matches `^[A-Za-z0-9._:-]{1,128}$` (otherwise generates a UUIDv4), increments `fluxgate_http_requests_in_progress`, and logs `"Request received"`.
2. **Authenticate (`get_client`):** Validates either `X-API-Key` or `Authorization: Bearer <jwt>`. Providing neither or both returns `401`.
3. **Validate path (`_validate_request_path`):** Inspects both `raw_path` and `request.url.path`, iteratively URL-decoding up to 10 passes. Rejects forbidden encodings (`%2e`, `%2f`, `%5c`, `%00`), unsafe patterns (`//`, `\`, `\x00`, `.`/`..` segments), or encoding nested beyond 10 passes with `400`.
4. **Match route (`RouteRegistry.match`):** Longest-prefix match enforcing path-segment boundaries (`404` if unmatched).
5. **Authorize (`authorize_route`):** Checks route `required_permissions` against verified JWT `permissions` or server-side `CLIENT_PERMISSIONS` (`403` on missing permissions).
6. **Resolve policy (`get_policy`):** Looks up client rate-limit policy in `POLICIES` (fail-closed `403` if unconfigured).
7. **Rate limit (`RedisRateLimiter.check`):** Runs `sliding_window.lua` atomically in Redis. Fails closed with `503` on Redis error/timeout and returns `429` with `Retry-After` when the quota is exceeded.
8. **Read & cap request body (`_read_request_body`):** Validates `Content-Length`, streams `request.stream()` while enforcing `FLUXGATE_MAX_REQUEST_BODY_BYTES` (`413` on overflow, `400` on invalid length or client disconnect), and buffers the exact original bytes *before* acquiring a circuit-breaker probe.
9. **Resolve upstream URL (`RouteRegistry.resolve`):** Combines the matched upstream origin with the stripped path suffix and query string.
10. **Acquire circuit-breaker permission (`allow_request`):** Fast-fails with `503` if the upstream circuit is `OPEN` or another `HALF_OPEN` probe is active.
11. **Build & forward request (protected `try/finally`):** Inside the probe-guarded block, filters outbound headers, sets authoritative `X-Request-ID`, calls `http_client.build_request(...)`, sends via `http_client.send(..., stream=True)`, and reads raw response chunks up to `FLUXGATE_MAX_RESPONSE_BODY_BYTES` (`502` on overflow without incrementing `failure_count`). Records failure on status `>= 500`, `httpx.TimeoutException` (`504`), or `httpx.RequestError` (`502`), and success on status `< 500`. The `finally` block closes the upstream response and calls `asyncio.shield(circuit_breaker.release_probe())` whenever no outcome was recorded.
12. **Response & middleware egress:** Strips hop-by-hop and gateway-owned upstream headers, computes `Content-Length` if absent on non-`HEAD`/`204`/`304` responses, attaches `X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-Request-ID`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, and `Cache-Control: no-store` on `401`/`403`/`429`/`5xx` (overriding any conflicting or duplicate upstream headers), records Prometheus metrics, and emits a structured JSON completion log.

---

## Security Design

### Authentication & Authorization

- **API keys (`app/core/identity.py`):**
  - Raw API keys are never stored. Both `create_api_key()` and `FLUXGATE_API_KEYS` store only 64-character lowercase SHA-256 hex digests in `API_KEYS`.
  - `FLUXGATE_API_KEYS` accepts a JSON object mapping pre-hashed SHA-256 hex digests to non-empty `client_id` strings. It rejects invalid JSON, non-object payloads, malformed digests, duplicate keys (including case variants), and invalid client IDs without echoing secrets or hashes in errors or logs.
  - `load_api_keys_from_env()` parses and validates the entire configuration *outside* `_API_KEYS_LOCK`, then acquires `_API_KEYS_LOCK` only to replace `API_KEYS` in place (`clear()` followed by `update()`). Existing dictionary references are preserved, invalid reloads leave the prior registry untouched, removed keys cease to authenticate immediately, and `FLUXGATE_API_KEYS="{}"` clears all keys. Leaving `FLUXGATE_API_KEYS` unset or empty is a no-op.
  - `_authenticate_api_key()` acquires `_API_KEYS_LOCK` to take an immutable snapshot of `(stored_hash, client_id, active)` entries and compares digests using `hmac.compare_digest`. Concurrent authentication calls observe either the complete old registry or the complete new registry, never an empty or partially replaced state. `create_api_key()` and `revoke_api_key()` use the same lock.
- **RS256 JWT (`app/core/jwt.py`):**
  - Disabled unless `FLUXGATE_JWT_PUBLIC_KEY_PATH` is set.
  - Enforces `algorithms=["RS256"]`, `issuer`, `audience`, required claims (`exp`, `iat`, `iss`, `aud`, `sub`, `client_id`), and strict `permissions` list validation (non-empty strings, no surrounding whitespace, no duplicates).
- **Dual-auth rejection:** Requests supplying both `X-API-Key` and `Authorization` are rejected with `401`.
- **Route-level RBAC (`app/core/authorization.py`):** API-key clients use server-side `CLIENT_PERMISSIONS`; JWT clients use verified token `permissions`.

### Header Filtering

- **Stripped from outbound requests:** `Authorization`, `X-API-Key`, `X-Client-ID`, `X-Tenant-ID`, `X-User-ID`, `X-Roles`, `X-Permissions`, `X-Authenticated-User`, `X-Authenticated-Tenant`, `Forwarded`, `X-Real-IP`, **all** `X-Forwarded-*` headers (matched by prefix, covering `X-Forwarded-For`, `X-Forwarded-Host`, `X-Forwarded-Proto`, `X-Forwarded-Port`, `X-Forwarded-Prefix`, `X-Forwarded-User`, `X-Forwarded-Client-Cert`, and custom variants), `Host`, `Content-Length`, standard hop-by-hop headers, and headers nominated by `Connection`.
- **Overridden on responses:** `X-Request-ID`, `X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, and (for `401`, `403`, `429`, and `5xx`) `Cache-Control: no-store`.

### Path Validation

`_validate_request_path()` checks both `request.scope["raw_path"]` and `request.url.path`, running `urllib.parse.unquote` iteratively up to 10 passes:

- Rejects `%2e`, `%2f`, `%5c`, and `%00` (case-insensitive) at any decode pass, stopping single-, double-, and nested-encoded traversal and separator inputs (such as `%2e%2e`, `%252e%252e`, `%25%32%65%25%32%65`, `%252f`, `%255c`, `%2500`).
- Rejects `//`, `\`, `\x00`, `.`, and `..` path segments at any decode pass.
- Rejects paths still changing after 10 decode passes (excessively nested percent-encoding).
- Permits ordinary encoded characters such as `%20` and literal `%25` once decoding stabilizes.
- Does not modify query strings and does not attempt general Unicode/confusable path canonicalization beyond the checks above.

### Default In-Memory Client Configuration

| `client_id` | Permissions | Rate-Limit Policy |
| --- | --- | --- |
| `client_123` | `auth:read`, `billing:read`, `products:read` | `5` requests / `60s` |
| `client_456` | `billing:read` | `100` requests / `60s` |

---

## Distributed Sliding-Window Rate Limiting

FluxGate enforces quotas with `app/core/scripts/sliding_window.lua`, executed atomically inside Redis:

1. Reads Redis server clock (`TIME`) so all gateway replicas share a single clock.
2. Removes expired entries older than `now_ms - window_ms` with `ZREMRANGEBYSCORE`.
3. Counts remaining active entries with `ZCARD`.
4. Rejects if `request_count >= limit` without inserting the rejected request, returning `retry_after_ms` based on the oldest active entry.
5. Otherwise inserts a UUIDv4 member scored at `now_ms` (`ZADD`), refreshes TTL (`PEXPIRE`), and returns the updated count.

Redis errors or timeouts fail closed with HTTP `503`. Responses include `X-RateLimit-Limit` and `X-RateLimit-Remaining`; `429` responses also include `Retry-After` (seconds, minimum `1`).

---

## Circuit Breaker Behavior

Each upstream origin receives an independent `CircuitBreaker` (`app/core/circuit_breaker.py`, default `failure_threshold=5`, `recovery_timeout=30.0`):

- **`CLOSED`:** Forwards traffic normally. Upstream `>= 500` responses, timeouts, and request errors increment `failure_count`; responses `< 500` reset `failure_count` to `0`.
- **`OPEN`:** Fast-fails with `503` without contacting the upstream. After `recovery_timeout` seconds, the next request transitions the breaker to `HALF_OPEN`.
- **`HALF_OPEN`:** Allows exactly one recovery probe (`probe_in_progress = True`); concurrent requests receive `503`. Success closes the circuit; failure reopens it.
- **Probe safety:** Request bodies are read before acquiring a probe. After `allow_request()` succeeds, everything—including `http_client.build_request()`, `http_client.send()`, and bounded response reading—executes inside a guarded `try/finally`. On `asyncio.CancelledError`, unexpected exceptions, or oversized upstream responses (`502`), the stream is closed and `asyncio.shield(release_probe())` releases the probe without incrementing `failure_count`.

---

## Observability & Health Checks

- **Structured JSON logs (`app/observability/logging.py`):** Outputs `timestamp`, `level`, `logger`, `message`, and allowlisted fields (`request_id`, `method`, `route`, `status_code`, `duration_ms`). Raw query strings, headers, request/response bodies, API keys, hashes, and passwords are not logged. `httpx` and `httpcore` loggers are set to `WARNING` to prevent `INFO` outbound URL/query-string logs; the Docker image runs Uvicorn with `--no-access-log`.
- **Health & readiness (`app/api/health.py`):** `GET /health` reports process liveness; `GET /ready` executes `redis.ping()` and returns `503` if Redis is unavailable.
- **Prometheus metrics (`app/observability/metrics.py`):** Mounted at `/metrics/` when `FLUXGATE_ENABLE_METRICS=true` (local default; disabled in Docker). Tracks `fluxgate_http_requests_total`, `fluxgate_http_request_duration_seconds`, and `fluxgate_http_requests_in_progress` (excluding `/metrics*` scraping traffic).
- **OpenAPI docs:** Enabled locally at `/docs`, `/redoc`, and `/openapi.json` (`FLUXGATE_ENABLE_DOCS=true`) and disabled in Docker (`false`). The wildcard `/api/{path:path}` proxy route sets `include_in_schema=False` so `/health` and `/ready` remain cleanly documented without duplicate operation ID warnings.

---

## Configuration Reference

Copy [.env.example](.env.example) to `.env` for local or Compose usage. Never commit `.env`.

| Variable | Default (Local / Docker) | Purpose |
| --- | --- | --- |
| `REDIS_PASSWORD` | unset / **required** | Redis `--requirepass` secret; Compose fails if unset. |
| `REDIS_URL` | `redis://localhost:6379/0` / `redis://redis:6379/0` | Redis URL (`redis://`, `rediss://`, or `unix://`). |
| `REDIS_PORT` | `6379` | Loopback-only host port mapped to Redis `6379` (`127.0.0.1`). |
| `REDIS_SOCKET_CONNECT_TIMEOUT` | `2.0` | Redis connect timeout in seconds (finite positive number). |
| `REDIS_SOCKET_TIMEOUT` | `2.0` | Redis socket read/write timeout in seconds (finite positive number). |
| `REDIS_HEALTH_CHECK_INTERVAL` | `30` | Redis idle connection health-check interval in seconds (positive integer). |
| `FLUXGATE_PORT` | `8080` | Host port or port range (e.g., `8080-8081`) mapped to container port `8000`. |
| `ROUTES_CONFIG_PATH` | `config/routes.yaml` / `/app/config/routes.docker.yaml` | Path to YAML routing configuration file. |
| `FLUXGATE_API_KEYS` | unset (no-op) | JSON object mapping 64-char SHA-256 hex digests to `client_id`. |
| `FLUXGATE_JWT_PUBLIC_KEY_PATH` | unset (disabled) | Path to PEM-encoded RS256 public key. |
| `FLUXGATE_JWT_ISSUER` | `authcore` | Expected JWT `iss` claim. |
| `FLUXGATE_JWT_AUDIENCE` | `fluxgate` | Expected JWT `aud` claim. |
| `FLUXGATE_ENABLE_DOCS` | `true` / `false` | Enables `/docs`, `/redoc`, and `/openapi.json`. |
| `FLUXGATE_ENABLE_METRICS` | `true` / `false` | Mounts Prometheus `/metrics/`. |
| `FLUXGATE_MAX_REQUEST_BODY_BYTES` | `1048576` (1 MiB) | Maximum inbound request body size (`413` on overflow). |
| `FLUXGATE_MAX_RESPONSE_BODY_BYTES` | `5242880` (5 MiB) | Maximum buffered upstream response size (`502` on overflow). |

### Redis URL Validation & Credentials (`app/core/redis_client.py`)

- Supported schemes: `redis://`, `rediss://`, and `unix://`.
- For `redis://` and `rediss://`, `REDIS_URL` must include a hostname, an optional valid port (`1..65535`), and an optional numeric database index. For `unix://`, a socket path is required.
- Ambiguous/conflicting credential configuration is rejected with a `ValueError` (without echoing the URL or password) whenever `REDIS_PASSWORD` is non-empty **and** `REDIS_URL` also contains a username or password (for example, `redis://:pass@host:6379/0`, `redis://user:pass@host:6379/0`, `redis://:@host:6379/0`, or `redis://user@host:6379/0`).
- Local URL-only auth (`rediss://user:pass@host:6380/0` with `REDIS_PASSWORD` unset) and Docker split config (`REDIS_URL=redis://redis:6379/0` with `REDIS_PASSWORD` set) are both supported.

### Route Config (`config/routes.yaml` / `config/routes.docker.yaml`)

```yaml
routes:
  - prefix: /api/products
    upstream: http://localhost:8003
    required_permissions:
      - products:read
```

`RouteConfig` enforces unique, normalized prefixes (no trailing slash, `//`, `\`, `?`, `#`, `.`, `..`) and clean `http`/`https` upstream origins (no credentials, path, query, or fragment).

---

## Local Development

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# Start authenticated Redis (bound to 127.0.0.1:6379)
export REDIS_PASSWORD="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
docker compose up -d redis

# Run FluxGate locally (docs and metrics enabled by default)
uvicorn app.main:app --reload --port 8080
```

- OpenAPI docs: `http://127.0.0.1:8080/docs`
- Prometheus metrics: `http://127.0.0.1:8080/metrics/`

---

## Docker Compose Deployment & Scaling

```bash
# Generate a Redis password
export REDIS_PASSWORD="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"

# Validate Compose config (fails if REDIS_PASSWORD is unset)
docker compose config --quiet

# Single gateway replica on http://localhost:8080
docker compose up --build -d --wait

# Two gateway replicas on http://localhost:8080 and http://localhost:8081
FLUXGATE_PORT=8080-8081 docker compose up --build -d --scale fluxgate=2 --wait

# Stop containers without deleting Redis data volume
docker compose down
```

Do not pass `-v` to `docker compose down` unless you intend to delete the `fluxgate_redis_data` volume.

---

## Reproducible Demo Procedure

Uses the `e2e` Compose profile with zero-dependency mock upstreams (`scripts/mock_upstream.py`) and ephemeral credentials:

```bash
# 1. Generate ephemeral Redis password and API keys (only SHA-256 hashes enter the container)
export REDIS_PASSWORD="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
export KEY_123="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
export KEY_456="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
HASH_123="$(python3 -c 'import hashlib, os; print(hashlib.sha256(os.environ["KEY_123"].encode()).hexdigest())')"
HASH_456="$(python3 -c 'import hashlib, os; print(hashlib.sha256(os.environ["KEY_456"].encode()).hexdigest())')"
export FLUXGATE_API_KEYS="{\"$HASH_123\":\"client_123\",\"$HASH_456\":\"client_456\"}"

# 2. Start FluxGate, authenticated Redis, and mock upstreams
docker compose --profile e2e up --build -d --wait

# 3. Health and readiness
curl -i http://localhost:8080/health
curl -i http://localhost:8080/ready

# 4. Missing credentials -> 401 (Cache-Control: no-store)
curl -i http://localhost:8080/api/products/items

# 5. Insufficient permissions -> 403 (forged X-Permissions ignored)
curl -i -H "X-API-Key: $KEY_456" -H "X-Permissions: products:read" http://localhost:8080/api/products/items

# 6. Authorized proxy -> 200 (identity and X-Forwarded-* headers stripped)
curl -i -H "X-API-Key: $KEY_123" -H "X-Client-ID: spoofed" -H "X-Forwarded-For: 203.0.113.10" http://localhost:8080/api/products/items

# 7. Distributed rate limiting -> 5x 200, then 429 with Retry-After
for i in $(seq 1 6); do
  curl -s -o /dev/null -w "req $i -> %{http_code}\n" -H "X-API-Key: $KEY_123" http://localhost:8080/api/auth/users
done

# 8. Circuit breaker -> 5x upstream 500 opens breaker; next call returns 503
for i in $(seq 1 5); do
  curl -s -o /dev/null -w "fail $i -> %{http_code}\n" -H "X-API-Key: $KEY_456" http://localhost:8080/api/billing/status/500
done
curl -i -H "X-API-Key: $KEY_456" http://localhost:8080/api/billing/invoices

# 9. Clean up (preserves fluxgate_redis_data volume)
docker compose --profile e2e down
```

---

## Testing & Verification

```bash
# Lint
.venv/bin/ruff check .

# Unit and Redis integration suite
REDIS_URL=redis://127.0.0.1:6379/0 REDIS_PASSWORD="$REDIS_PASSWORD" .venv/bin/pytest -v

# Live Docker Compose E2E suite (requires --profile e2e running)
FLUXGATE_E2E_URL=http://localhost:8080 \
FLUXGATE_E2E_CLIENT_123_KEY="$KEY_123" \
FLUXGATE_E2E_CLIENT_456_KEY="$KEY_456" \
.venv/bin/pytest tests/e2e -v
```

Latest verified local results:

- **Ruff (`.venv/bin/ruff check .`):** passed (`All checks passed!`).
- **Unit and integration tests (`.venv/bin/pytest -v`):** **188 passed, 10 skipped, 2 warnings** (the 10 skipped tests are the E2E tests in `tests/e2e/`, skipped when the required E2E environment variables are not set; the 2 warnings are `StarletteDeprecationWarning` from `fastapi.testclient` with `httpx` and `InsecureKeyLengthWarning` from the intentional 11-byte HS256 token in `test_jwt_unsupported_algorithm`).
- **Live Docker E2E suite (`.venv/bin/pytest tests/e2e -v`):** **10 passed** (1 warning: `StarletteDeprecationWarning`), executed against Compose `--profile e2e` with ephemeral API keys and a temporary read-only RS256 public key mount.

---

## CI/CD

[.github/workflows/ci.yml](.github/workflows/ci.yml) defines two GitHub Actions jobs triggered on pushes and pull requests to `main` (with `permissions: contents: read`):

1. **`test`:** Checks out the repo, sets up Python 3.12, installs `.[dev]`, runs `ruff check .`, starts an authenticated `redis:7.4-alpine` container using a per-run masked password, executes `pytest -v`, and removes the container in an `always()` step.
2. **`docker`:** Checks out the repo, sets up Python 3.12, installs `.[dev]`, verifies Compose rejects missing `REDIS_PASSWORD`, validates `docker compose --profile e2e config --quiet`, builds `fluxgate:ci`, generates masked ephemeral API keys, SHA-256 hashes, `REDIS_PASSWORD`, and an RS256 keypair inside `$RUNNER_TEMP`, starts the live Compose `--profile e2e` stack, waits for `http://localhost:8080/ready`, runs `pytest tests/e2e -v`, checks `docker compose logs fluxgate` for leaked secrets, and always runs `docker compose --profile e2e ... down` (without `-v`, preserving the Redis volume) and deletes the temporary files.

The workflow does not publish images or deploy. On the published release commit `8fe75ea`, [GitHub Actions run #51931129834](https://github.com/RKS-ai-coder/fluxgate/actions/runs/51931129834) passed both the `test` and `docker` jobs.

---

## Load-Testing Methodology & Measured Results

Load tests use [scripts/load_test.py](scripts/load_test.py) (`httpx.AsyncClient` and `asyncio`) against the hardened Docker Compose stack (authenticated Redis 7.4, `--no-access-log`, `httpx`/`httpcore` suppressed to `WARNING`, stdlib mock upstreams). Rate-limit keys were reset in Redis before each scenario.

### 2-Replica Stack Measurements (`:8080` & `:8081`)

| Scenario | Target(s) | Req / Conc | RPS | Statuses | Errors | p50 / p95 / p99 / max (ms) |
| --- | --- | --- | --- | --- | --- | --- |
| Baseline `/health` | `:8080` | 500 / 25 | 142.28 | `200`: 500 | 0 | 115.89 / 438.18 / 622.35 / 1124.79 |
| Proxy throughput (`client_456`, limit `100/60s`) | `:8081` → `upstream-billing` | 100 / 20 | 71.62 | `200`: 100 | 0 | 235.82 / 415.09 / 555.48 / 813.67 |
| Single-replica rate-limit burst (`client_123`, limit `5/60s`) | `:8080` | 60 / 60 | 119.09 | `200`: 5, `429`: 55 | 0 | 351.85 / 410.82 / 419.83 / 426.68 |
| 2-replica distributed rate-limit burst (`client_123`, limit `5/60s`) | `:8080` + `:8081` | 60 / 60 | 101.20 | `200`: 5, `429`: 55 | 0 | 423.73 / 488.28 / 500.11 / 500.93 |
| Already-open circuit fast-fail (`upstream-billing/status/500`) | `:8080` | 40 / 10 | 170.81 | `503`: 40 | 0 | 37.70 / 82.82 / 105.13 / 105.13 |

### Isolated Fresh-Breaker Measurement (Single Replica, `:8080`)

| Scenario | Target | Req / Conc | RPS | Statuses | Errors | p50 / p95 / p99 / max (ms) |
| --- | --- | --- | --- | --- | --- | --- |
| Fresh `CLOSED` breaker (`upstream-billing/status/500`, threshold `5`) | `:8080` | 40 / 10 | 118.95 | `500`: 11, `503`: 29 | 0 | 35.26 / 189.60 / 204.54 / 204.54 |

Because 10 requests were concurrently in flight while the breaker was `CLOSED`, 11 upstream `500` responses completed before the threshold transitioned the breaker to `OPEN`; the remaining 29 requests fast-failed with `503`.

These figures reflect local Docker networking with single-process stdlib mock upstreams on a developer machine and are not production multi-host benchmarks.

---

## Known Limitations & Design Boundaries

These trade-offs are intentional in v0.1.0 and represent clear next steps for production evolution:

- **In-memory API-key and policy registries:** `API_KEYS`, `CLIENT_PERMISSIONS`, and `POLICIES` live in process memory. Key revocation, dynamic policy updates, and multi-replica key synchronization require a persistent backing store or external control plane.
- **In-memory circuit-breaker state:** `CircuitBreakerRegistry` is per process and not shared across gateway replicas, so each replica tracks upstream health independently.
- **Buffered request and response bodies:** Payloads are read into memory within configured limits (`1 MiB` request, `5 MiB` response) rather than streamed end-to-end.
- **No pre-authentication IP throttling:** Unauthenticated requests fail in memory with `401` without hitting Redis, but there is no edge or IP-based flood protection before authentication.
- **Docker metrics disabled by default:** `/metrics/` is turned off in Docker (`FLUXGATE_ENABLE_METRICS=false`) rather than exposed on a separate internal-only scrape port.
- **Redis `--requirepass` instead of ACLs:** Compose authenticates the default Redis user with `--requirepass` rather than a least-privilege Redis ACL user restricting permitted commands.
- **Single-worker container:** Each gateway container runs one Uvicorn worker and expects TLS termination and load balancing to sit in front of replicas in production.

---

## License

Licensed under the [MIT License](LICENSE). Copyright (c) 2026 Rahul Kumar Sahu.
