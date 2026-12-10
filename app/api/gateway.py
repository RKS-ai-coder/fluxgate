import math

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from redis.exceptions import RedisError

from app.core.authorization import authorize_route
from app.core.circuit_breaker import CircuitOpenError
from app.core.identity import get_client
from app.core.policy import get_policy

router = APIRouter(tags=["Gateway"])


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
        if name.decode("latin-1").lower() not in excluded
    ]


def filter_response_headers(headers):
    excluded = HOP_BY_HOP_HEADERS | get_connection_headers(headers)

    return [
        (name, value)
        for name, value in headers.raw
        if name.decode("latin-1").lower() not in excluded
    ]


@router.api_route(
    "/api/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
)
async def gateway(request: Request, path: str):
    # 1. Authenticate the client
    client_id = get_client(request)

    # 2. Match the configured route
    registry = request.app.state.route_registry
    route = registry.match(request.url.path)

    if route is None:
        raise HTTPException(
            status_code=404,
            detail="No upstream route configured",
        )

    # 3. Authorize access to the route
    authorize_route(
        request=request,
        client_id=client_id,
        required_permissions=route.required_permissions,
    )

    # 4. Resolve the client's rate-limit policy
    policy = get_policy(client_id)

    # 5. Enforce distributed rate limiting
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

    # 6. Resolve upstream URL
    upstream_url = registry.resolve(
        path=request.url.path,
        query=request.url.query,
    )

    # 7. Check the upstream circuit breaker
    circuit_breaker = request.app.state.circuit_breakers.get(
        route.upstream
    )

    try:
        await circuit_breaker.allow_request()
    except CircuitOpenError as exc:
        raise HTTPException(
            status_code=503,
            detail="Upstream circuit breaker is open",
        ) from exc

    # 8. Prepare outgoing request
    http_client: httpx.AsyncClient = request.app.state.http_client

    request_body = await request.body()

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

    # 9. Forward request and collect upstream response
    upstream_response = None

    try:
        upstream_response = await http_client.send(
            outbound_request,
            stream=True,
        )

        response_body = b"".join(
            [
                chunk
                async for chunk in upstream_response.aiter_raw()
            ]
        )

        # Record upstream outcome
        if upstream_response.status_code >= 500:
            await circuit_breaker.record_failure()
        else:
            await circuit_breaker.record_success()

    except httpx.TimeoutException as exc:
        await circuit_breaker.record_failure()

        raise HTTPException(
            status_code=504,
            detail="Upstream request timed out",
        ) from exc

    except httpx.RequestError as exc:
        await circuit_breaker.record_failure()

        raise HTTPException(
            status_code=502,
            detail="Upstream service unavailable",
        ) from exc

    finally:
        if upstream_response is not None:
            await upstream_response.aclose()

    # 10. Return upstream response
    response = Response(
        content=response_body,
        status_code=upstream_response.status_code,
    )

    response.raw_headers = filter_response_headers(
        upstream_response.headers
    )

    for name, value in rate_limit_headers.items():
        response.headers[name] = value

    return response
