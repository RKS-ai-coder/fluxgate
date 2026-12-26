import asyncio
import math
import os
from urllib.parse import unquote

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from redis.exceptions import RedisError
from starlette.requests import ClientDisconnect

from app.core.authorization import authorize_route
from app.core.circuit_breaker import CircuitOpenError
from app.core.identity import get_client
from app.core.policy import get_policy

router = APIRouter(tags=["Gateway"])

DEFAULT_MAX_REQUEST_BODY_BYTES = 1_048_576
DEFAULT_MAX_RESPONSE_BODY_BYTES = 5_242_880

_FORBIDDEN_RAW_PATH_SEQUENCES = ("%2e", "%2f", "%5c", "%00")
_MAX_PATH_DECODE_PASSES = 10


HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "proxy-connection",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}

RESERVED_HEADERS = {
    "authorization",
    "x-api-key",
    "x-client-id",
    "x-tenant-id",
    "x-user-id",
    "x-roles",
    "x-permissions",
    "x-authenticated-user",
    "x-authenticated-tenant",
    "forwarded",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-proto",
    "x-real-ip",
}


def get_connection_headers(headers) -> set[str]:
    connection_value = headers.get("connection", "")

    return {
        header.strip().lower()
        for header in connection_value.split(",")
        if header.strip()
    }


def filter_request_headers(headers):
    excluded = (
        HOP_BY_HOP_HEADERS
        | get_connection_headers(headers)
        | RESERVED_HEADERS
    )

    excluded.update({"host", "content-length"})

    return [
        (name, value)
        for name, value in headers.raw
        if (
            (header_name := name.decode("latin-1").lower()) not in excluded
            and not header_name.startswith("x-forwarded-")
        )
    ]


GATEWAY_OWNED_RESPONSE_HEADERS = {
    "x-request-id",
    "x-ratelimit-limit",
    "x-ratelimit-remaining",
    "x-content-type-options",
    "x-frame-options",
}


def filter_response_headers(headers):
    excluded = (
        HOP_BY_HOP_HEADERS
        | get_connection_headers(headers)
        | GATEWAY_OWNED_RESPONSE_HEADERS
    )

    return [
        (name, value)
        for name, value in headers.raw
        if (
            (header_name := name.decode("latin-1").lower()) not in excluded
            and not header_name.startswith("x-forwarded-")
        )
    ]


def _parse_body_limit_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if not raw:
        return default

    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a positive integer") from exc

    if value <= 0:
        raise ValueError(f"{name} must be a positive integer")

    return value


def load_body_limits() -> tuple[int, int]:
    return (
        _parse_body_limit_env(
            "FLUXGATE_MAX_REQUEST_BODY_BYTES",
            DEFAULT_MAX_REQUEST_BODY_BYTES,
        ),
        _parse_body_limit_env(
            "FLUXGATE_MAX_RESPONSE_BODY_BYTES",
            DEFAULT_MAX_RESPONSE_BODY_BYTES,
        ),
    )


def _has_unsafe_path_pattern(path: str) -> bool:
    return (
        "//" in path
        or "\\" in path
        or "\x00" in path
        or any(part in {".", ".."} for part in path.split("/"))
    )


def _validate_request_path(request: Request) -> None:
    raw_path = request.scope.get("raw_path", b"").decode("latin-1")

    for candidate in (raw_path, request.url.path):
        current = candidate
        if any(seq in current.lower() for seq in _FORBIDDEN_RAW_PATH_SEQUENCES):
            raise HTTPException(status_code=400, detail="Invalid request path")
        if _has_unsafe_path_pattern(current):
            raise HTTPException(status_code=400, detail="Invalid request path")

        for _ in range(_MAX_PATH_DECODE_PASSES):
            decoded = unquote(current)
            if decoded == current:
                break
            if any(seq in decoded.lower() for seq in _FORBIDDEN_RAW_PATH_SEQUENCES):
                raise HTTPException(status_code=400, detail="Invalid request path")
            if _has_unsafe_path_pattern(decoded):
                raise HTTPException(status_code=400, detail="Invalid request path")
            current = decoded
        else:
            raise HTTPException(status_code=400, detail="Invalid request path")


async def _read_request_body(request: Request, max_bytes: int) -> bytes:
    content_length_header = request.headers.get("content-length")
    if content_length_header is not None:
        try:
            content_length = int(content_length_header)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail="Invalid Content-Length header",
            ) from exc

        if content_length < 0:
            raise HTTPException(
                status_code=400,
                detail="Invalid Content-Length header",
            )

        if content_length > max_bytes:
            raise HTTPException(
                status_code=413,
                detail="Request body exceeded maximum allowed size",
            )

    chunks: list[bytes] = []
    total_bytes = 0

    try:
        async for chunk in request.stream():
            total_bytes += len(chunk)
            if total_bytes > max_bytes:
                raise HTTPException(
                    status_code=413,
                    detail="Request body exceeded maximum allowed size",
                )
            chunks.append(chunk)
    except ClientDisconnect as exc:
        raise HTTPException(
            status_code=400,
            detail="Client disconnected while reading request body",
        ) from exc

    return b"".join(chunks)


@router.api_route(
    "/api/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
    include_in_schema=False,
)
async def gateway(request: Request, path: str):
    # 1. Authenticate the client
    client_id = get_client(request)

    # 2. Validate path syntax before route matching
    _validate_request_path(request)

    # 3. Match the configured route
    registry = request.app.state.route_registry
    route = registry.match(request.url.path)

    if route is None:
        raise HTTPException(
            status_code=404,
            detail="No upstream route configured",
        )

    # 4. Authorize access to the route
    authorize_route(
        request=request,
        client_id=client_id,
        required_permissions=route.required_permissions,
    )

    # 5. Resolve the client's rate-limit policy
    policy = get_policy(client_id)

    # 6. Enforce distributed rate limiting
    rate_limiter = request.app.state.rate_limiter

    try:
        rate_limit_result = await rate_limiter.check(
            client_id=client_id,
            limit=policy.requests_limit,
            window_seconds=policy.window_seconds,
        )
    except (RedisError, TimeoutError) as exc:
        raise HTTPException(
            status_code=503,
            detail="Rate-limiting service temporarily unavailable",
        ) from exc

    remaining = max(
        policy.requests_limit - rate_limit_result.current_requests,
        0,
    )

    rate_limit_headers = {
        "X-RateLimit-Limit": str(policy.requests_limit),
        "X-RateLimit-Remaining": str(remaining),
    }

    if not rate_limit_result.allowed:
        retry_after = max(
            1,
            math.ceil(rate_limit_result.retry_after_ms / 1000),
        )

        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded",
            headers={
                **rate_limit_headers,
                "Retry-After": str(retry_after),
            },
        )

    # 7. Read and cap request body before acquiring a circuit-breaker probe
    max_request_body_bytes = request.app.state.max_request_body_bytes
    max_response_body_bytes = request.app.state.max_response_body_bytes
    request_body = await _read_request_body(request, max_request_body_bytes)

    # 8. Resolve upstream URL
    upstream_url = registry.resolve(
        path=request.url.path,
        query=request.url.query,
    )

    # 9. Check the upstream circuit breaker
    circuit_breaker = request.app.state.circuit_breakers.get(
        route.upstream
    )

    try:
        circuit_generation = await circuit_breaker.allow_request()
    except CircuitOpenError as exc:
        raise HTTPException(
            status_code=503,
            detail="Upstream circuit breaker is open",
        ) from exc

    # 10. Prepare and forward outgoing request under circuit-breaker probe guard
    upstream_response = None
    outcome_recorded = False

    try:
        http_client: httpx.AsyncClient = request.app.state.http_client

        outbound_headers = [
            (name, value)
            for name, value in filter_request_headers(request.headers)
            if name.decode("latin-1").lower() != "x-request-id"
        ]

        outbound_headers.append(
            (
                b"x-request-id",
                request.state.request_id.encode("utf-8"),
            )
        )

        outbound_request = http_client.build_request(
            method=request.method,
            url=upstream_url,
            headers=outbound_headers,
            content=request_body,
        )

        upstream_response = await http_client.send(
            outbound_request,
            stream=True,
        )

        response_chunks: list[bytes] = []
        response_bytes = 0

        async for chunk in upstream_response.aiter_raw():
            response_bytes += len(chunk)
            if response_bytes > max_response_body_bytes:
                raise HTTPException(
                    status_code=502,
                    detail="Upstream response exceeded maximum allowed size",
                )
            response_chunks.append(chunk)

        response_body = b"".join(response_chunks)

        # Record upstream outcome
        if upstream_response.status_code >= 500:
            await circuit_breaker.record_failure(circuit_generation)
        else:
            await circuit_breaker.record_success(circuit_generation)
        outcome_recorded = True

    except httpx.TimeoutException as exc:
        await circuit_breaker.record_failure(circuit_generation)
        outcome_recorded = True

        raise HTTPException(
            status_code=504,
            detail="Upstream request timed out",
        ) from exc

    except httpx.RequestError as exc:
        await circuit_breaker.record_failure(circuit_generation)
        outcome_recorded = True

        raise HTTPException(
            status_code=502,
            detail="Upstream service unavailable",
        ) from exc

    finally:
        try:
            if upstream_response is not None:
                await upstream_response.aclose()
        finally:
            if not outcome_recorded:
                await asyncio.shield(
                    circuit_breaker.release_probe(circuit_generation)
                )

    # 12. Return upstream response
    response = Response(
        content=response_body,
        status_code=upstream_response.status_code,
    )

    response.raw_headers = filter_response_headers(
        upstream_response.headers
    )

    if (
        request.method != "HEAD"
        and upstream_response.status_code not in {204, 304}
        and "content-length" not in response.headers
    ):
        response.headers["Content-Length"] = str(len(response_body))

    for name, value in rate_limit_headers.items():
        response.headers[name] = value

    return response
