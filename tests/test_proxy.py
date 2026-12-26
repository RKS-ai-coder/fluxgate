import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.gateway import (
    filter_request_headers,
    filter_response_headers,
)
from app.core.identity import create_api_key
from app.main import app


class MockStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b'{"message": "upstream reached"}'

    async def aclose(self):
        pass


def test_proxy_forwards_request_and_returns_response(client, monkeypatch):
    captured = {}

    async def mock_send(self, request, **kwargs):
        captured["method"] = request.method
        captured["url"] = str(request.url)
        captured["body"] = request.content
        captured["stream"] = kwargs.get("stream")

        return httpx.Response(
            status_code=201,
            headers={"content-type": "application/json"},
            stream=MockStream(),
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    response = client.post(
        "/api/products/items/42?active=true",
        content=b'{"name": "test"}',
        headers={
            "X-Client-ID": "client_123",
            "Content-Type": "application/json",
        },
    )

    # Verify the request was forwarded correctly
    assert captured["method"] == "POST"
    assert captured["url"] == (
        "http://localhost:8003/items/42?active=true"
    )
    assert captured["body"] == b'{"name": "test"}'
    assert captured["stream"] is True

    # Verify the upstream response reached the client
    assert response.status_code == 201
    assert response.json() == {"message": "upstream reached"}
    assert response.headers["content-type"] == "application/json"


def test_proxy_timeout_returns_504(client, monkeypatch):

    async def mock_send(self, request, **kwargs):
        raise httpx.ReadTimeout("Upstream timed out", request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    response = client.get(
        "/api/products/items/42",
        headers={"X-Client-ID": "client_123"},
    )

    assert response.status_code == 504
    assert response.json()["detail"] == "Upstream request timed out"


def test_proxy_connection_error_returns_502(client, monkeypatch):

    async def mock_send(self, request, **kwargs):
        raise httpx.ConnectError(
            "Connection failed",
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    response = client.get(
        "/api/products/items/42",
        headers={"X-Client-ID": "client_123"},
    )

    assert response.status_code == 502
    assert response.json()["detail"] == "Upstream service unavailable"


def test_proxy_pool_timeout_returns_504(client, monkeypatch):
    async def mock_send(self, request, **kwargs):
        raise httpx.PoolTimeout(
            "Connection pool exhausted",
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    response = client.get("/api/products/items/42")

    assert response.status_code == 504
    assert response.json()["detail"] == "Upstream request timed out"


def test_request_headers_remove_hop_by_hop_and_reserved_headers():
    headers = httpx.Headers({
        "Authorization": "Bearer secret-jwt-token",
        "X-API-Key": "super_secret_key",
        "Host": "gateway.local",
        "Connection": "keep-alive, x-internal",
        "Keep-Alive": "timeout=5",
        "X-Internal": "secret",
        "X-Client-ID": "client_123",
        "X-Tenant-ID": "tenant_123",
        "X-Forwarded-For": "1.2.3.4",
        "X-Request-ID": "request_123",
        "Content-Type": "application/json",
    })

    filtered = {
        name.decode("latin-1").lower(): value.decode("latin-1")
        for name, value in filter_request_headers(headers)
    }

    assert "host" not in filtered
    assert "connection" not in filtered
    assert "keep-alive" not in filtered
    assert "x-internal" not in filtered

    assert "authorization" not in filtered
    assert "x-client-id" not in filtered
    assert "x-tenant-id" not in filtered
    assert "x-forwarded-for" not in filtered
    assert "x-api-key" not in filtered

    assert filtered["x-request-id"] == "request_123"
    assert filtered["content-type"] == "application/json"
    

def test_response_headers_remove_hop_by_hop_headers():
    headers = httpx.Headers({
        "Connection": "keep-alive, x-internal",
        "Keep-Alive": "timeout=5",
        "X-Internal": "secret",
        "Content-Type": "application/json",
    })

    filtered = {
        name.decode("latin-1").lower(): value.decode("latin-1")
        for name, value in filter_response_headers(headers)
    }

    assert "connection" not in filtered
    assert "keep-alive" not in filtered
    assert "x-internal" not in filtered
    assert filtered["content-type"] == "application/json"


#parametrized test
@pytest.mark.parametrize(
    "method",
    ["GET", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
)
def test_proxy_forwards_supported_methods(client, monkeypatch, method):
    captured = {}

    async def mock_send(self, request, **kwargs):
        captured["method"] = request.method
        captured["url"] = str(request.url)

        return httpx.Response(
            status_code=200,
            headers={"content-type": "application/json"},
            stream=MockStream(),
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    response = client.request(
        method,
        "/api/products/items/42",
        headers={"X-Client-ID": "client_123"},
    )

    assert captured["method"] == method
    assert captured["url"] == "http://localhost:8003/items/42"
    assert response.status_code == 200


# Test request forwarding
def test_proxy_preserves_body_query_and_filters_headers(client, monkeypatch):
    captured = {}

    async def mock_send(self, request, **kwargs):
        captured["method"] = request.method
        captured["url"] = str(request.url)
        captured["body"] = request.content
        captured["headers"] = request.headers

        return httpx.Response(
            status_code=200,
            headers={"content-type": "application/json"},
            stream=MockStream(),
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    request_body = b'{"name": "FluxGate", "active": true}'

    response = client.post(
        "/api/products/items/42?active=true&limit=10",
        content=request_body,
        headers={
            "X-Client-ID": "client_123",
            "X-Request-ID": "request_123",
            "Content-Type": "application/json",
        },
    )

    assert response.status_code == 200

    # Request data must remain unchanged
    assert captured["method"] == "POST"
    assert captured["url"] == (
        "http://localhost:8003/items/42?active=true&limit=10"
    )
    assert captured["body"] == request_body

    # Reserved identity headers must not reach the upstream
    assert "x-client-id" not in captured["headers"]
    assert "x-api-key" not in captured["headers"]

    # Ordinary application headers should be preserved
    assert captured["headers"]["x-request-id"] == "request_123"
    assert captured["headers"]["content-type"] == "application/json"


def test_proxy_preserves_upstream_status_and_headers(client, monkeypatch):

    async def mock_send(self, request, **kwargs):
        return httpx.Response(
            status_code=201,
            headers={
                "content-type": "application/json",
                "x-upstream-version": "v1",
                "x-internal": "secret",
                "connection": "keep-alive, x-internal",
                "keep-alive": "timeout=5",
            },
            stream=MockStream(),
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    response = client.get(
        "/api/products/items/42",
        headers={"X-Client-ID": "client_123"},
    )

    assert response.status_code == 201
    assert response.json() == {"message": "upstream reached"}

    assert response.headers["content-type"] == "application/json"
    assert response.headers["x-upstream-version"] == "v1"

    assert "connection" not in response.headers
    assert "keep-alive" not in response.headers
    assert "x-internal" not in response.headers
    

@pytest.mark.parametrize(
    "status_code",
    [400, 401, 403, 404, 422, 500, 503],
)
def test_proxy_preserves_upstream_error_status(
    client,
    monkeypatch,
    status_code,
):
    async def mock_send(self, request, **kwargs):
        return httpx.Response(
            status_code=status_code,
            headers={"content-type": "application/json"},
            stream=MockStream(),
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    response = client.get(
        "/api/products/items/42",
        headers={"X-Client-ID": "client_123"},
    )

    assert response.status_code == status_code
    assert response.json() == {"message": "upstream reached"}


def test_unknown_route_returns_404(client, monkeypatch):
    async def mock_send(self, request, **kwargs):
        pytest.fail("Upstream should not be contacted")

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    response = client.get(
        "/api/unknown/resource",
        headers={"X-Client-ID": "client_123"},
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "No upstream route configured"


def test_proxy_handles_empty_request_body(client, monkeypatch):
    captured = {}

    async def mock_send(self, request, **kwargs):
        captured["body"] = request.content

        return httpx.Response(
            status_code=200,
            stream=MockStream(),
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    response = client.get(
        "/api/products/items/42",
        headers={"X-Client-ID": "client_123"},
    )

    assert response.status_code == 200
    assert captured["body"] == b""



def test_api_key_client_with_permission_can_access_route(client, monkeypatch):
    async def mock_send(self, request, **kwargs):
        return httpx.Response(
            status_code=200,
            stream=MockStream(),
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    response = client.get("/api/products/items/42")

    assert response.status_code == 200


def test_api_key_client_without_permission_gets_403(monkeypatch):
    with TestClient(app) as test_client:
        api_key = create_api_key("client_456")
        test_client.headers["X-API-Key"] = api_key

        async def mock_send(self, request, **kwargs):
            pytest.fail("Unauthorized request reached upstream")

        monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

        response = test_client.get("/api/products/items/42")

    assert response.status_code == 403
    assert response.json()["detail"] == (
        "Insufficient permissions to access this route"
    )


@pytest.mark.asyncio
async def test_open_circuit_rejects_request_without_contacting_upstream(
    client,
    monkeypatch,
):
    route = client.app.state.route_registry.match(
        "/api/products/items/42"
    )

    breaker = client.app.state.circuit_breakers.get(route.upstream)

    # Trigger the failure threshold.
    gen = await breaker.allow_request()
    for _ in range(5):
        await breaker.record_failure(gen)

    async def mock_send(self, request, **kwargs):
        pytest.fail("Open circuit must not contact upstream")

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    response = client.get("/api/products/items/42")

    assert response.status_code == 503
    assert response.json()["detail"] == (
        "Upstream circuit breaker is open"
    )


@pytest.mark.parametrize(
    "bad_path",
    [
        "/api/products/%2e%2e/admin",
        "/api/products/%2E%2E/admin",
        "/api/products/%252e%252e/admin",
        "/api/products/%25252e%25252e/admin",
        "/api/products/%25%32%65%25%32%65/admin",
        "/api/products/%2e%252e/admin",
        "/api/products/a%2fb",
        "/api/products/a%252fb",
        "/api/products/a%25%32%66b",
        "/api/products/a%5cb",
        "/api/products/a%255cb",
        "/api/products/a%00b",
        "/api/products/a%2500b",
        "/api/products//double",
        "/api/products/" + "%25" * 12 + "2e",
    ],
)
def test_proxy_rejects_traversal_and_encoded_paths(
    client,
    monkeypatch,
    bad_path,
):
    async def mock_send(self, request, **kwargs):
        pytest.fail("Unsafe path must not reach upstream")

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    response = client.get(bad_path)

    assert response.status_code == 400
    assert response.json()["detail"] == "Invalid request path"


@pytest.mark.parametrize(
    "safe_path",
    [
        "/api/products/hello%20world",
        "/api/products/discount-100%25",
    ],
)
def test_proxy_allows_safe_percent_encoded_paths(
    client,
    monkeypatch,
    safe_path,
):
    async def mock_send(self, request, **kwargs):
        return httpx.Response(
            status_code=200,
            stream=MockStream(),
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    response = client.get(safe_path)
    assert response.status_code == 200


def test_load_body_limits_defaults_and_overrides(monkeypatch):
    from app.api.gateway import load_body_limits

    monkeypatch.delenv("FLUXGATE_MAX_REQUEST_BODY_BYTES", raising=False)
    monkeypatch.delenv("FLUXGATE_MAX_RESPONSE_BODY_BYTES", raising=False)
    assert load_body_limits() == (1_048_576, 5_242_880)

    monkeypatch.setenv("FLUXGATE_MAX_REQUEST_BODY_BYTES", "2048")
    monkeypatch.setenv("FLUXGATE_MAX_RESPONSE_BODY_BYTES", "4096")
    assert load_body_limits() == (2048, 4096)


@pytest.mark.parametrize(
    ("env_name", "bad_value"),
    [
        ("FLUXGATE_MAX_REQUEST_BODY_BYTES", "0"),
        ("FLUXGATE_MAX_REQUEST_BODY_BYTES", "-10"),
        ("FLUXGATE_MAX_REQUEST_BODY_BYTES", "abc"),
        ("FLUXGATE_MAX_RESPONSE_BODY_BYTES", "0"),
        ("FLUXGATE_MAX_RESPONSE_BODY_BYTES", "-5"),
        ("FLUXGATE_MAX_RESPONSE_BODY_BYTES", "1.5"),
    ],
)
def test_load_body_limits_rejects_invalid_values(
    monkeypatch,
    env_name,
    bad_value,
):
    from app.api.gateway import load_body_limits

    monkeypatch.setenv(env_name, bad_value)
    with pytest.raises(ValueError, match=env_name):
        load_body_limits()


def test_proxy_rejects_oversized_request_content_length(client, monkeypatch):
    client.app.state.max_request_body_bytes = 10

    async def mock_send(self, request, **kwargs):
        pytest.fail("Oversized request must not reach upstream")

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    response = client.post(
        "/api/products/items",
        content=b"0123456789X",
    )

    assert response.status_code == 413
    assert response.json()["detail"] == "Request body exceeded maximum allowed size"


def test_proxy_rejects_oversized_streamed_request_without_content_length(
    client,
    monkeypatch,
):
    client.app.state.max_request_body_bytes = 10

    async def mock_send(self, request, **kwargs):
        pytest.fail("Oversized streamed request must not reach upstream")

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    def chunks():
        yield b"012345"
        yield b"6789AB"

    response = client.post("/api/products/items", content=chunks())

    assert response.status_code == 413


def test_proxy_forwards_exact_boundary_request_body(client, monkeypatch):
    client.app.state.max_request_body_bytes = 10
    captured = {}

    async def mock_send(self, request, **kwargs):
        captured["body"] = request.content
        return httpx.Response(
            status_code=200,
            stream=MockStream(),
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    response = client.post(
        "/api/products/items",
        content=b"0123456789",
    )

    assert response.status_code == 200
    assert captured["body"] == b"0123456789"


@pytest.mark.parametrize("bad_length", ["-1", "not-a-number"])
def test_proxy_rejects_invalid_content_length(client, monkeypatch, bad_length):
    async def mock_send(self, request, **kwargs):
        pytest.fail("Request with invalid Content-Length must not reach upstream")

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    response = client.post(
        "/api/products/items",
        headers={"Content-Length": bad_length},
    )

    assert response.status_code == 400


@pytest.mark.asyncio
async def test_oversized_upstream_response_returns_502_and_releases_half_open_probe(
    client,
    monkeypatch,
):
    import asyncio

    from app.core.circuit_breaker import CircuitState

    client.app.state.max_response_body_bytes = 8
    route = client.app.state.route_registry.match("/api/products/items")
    breaker = client.app.state.circuit_breakers.get(route.upstream)
    breaker.failure_threshold = 1
    breaker.recovery_timeout = 0.01

    gen = await breaker.allow_request()
    await breaker.record_failure(gen)
    await asyncio.sleep(0.02)

    closed = False

    class OversizedStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"12345"
            yield b"67890"

        async def aclose(self):
            nonlocal closed
            closed = True

    async def mock_send(self, request, **kwargs):
        return httpx.Response(
            status_code=200,
            stream=OversizedStream(),
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    response = client.get("/api/products/items")

    assert response.status_code == 502
    assert closed is True
    assert breaker.state == CircuitState.HALF_OPEN
    assert breaker.probe_in_progress is False
    assert breaker.failure_count == 1


@pytest.mark.asyncio
async def test_half_open_probe_not_consumed_on_client_disconnect(
    client,
    monkeypatch,
):
    import asyncio

    from starlette.requests import ClientDisconnect
    from starlette.requests import Request as StarletteRequest

    from app.core.circuit_breaker import CircuitState

    route = client.app.state.route_registry.match("/api/products/items")
    breaker = client.app.state.circuit_breakers.get(route.upstream)
    breaker.failure_threshold = 1
    breaker.recovery_timeout = 0.01

    gen = await breaker.allow_request()
    await breaker.record_failure(gen)
    await asyncio.sleep(0.02)

    async def disconnecting_stream(self):
        raise ClientDisconnect()
        yield b""

    monkeypatch.setattr(StarletteRequest, "stream", disconnecting_stream)

    async def mock_send(self, request, **kwargs):
        pytest.fail("Disconnected request must not reach upstream")

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    response = client.post("/api/products/items", content=b"abc")

    assert response.status_code == 400
    assert breaker.probe_in_progress is False
    assert breaker.state == CircuitState.OPEN
    assert breaker.failure_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("exc_type", [asyncio.CancelledError, RuntimeError])
async def test_half_open_probe_released_on_cancellation_or_unexpected_error(
    monkeypatch,
    exc_type,
):
    import asyncio

    from starlette.requests import Request as StarletteRequest

    from app.api.gateway import gateway
    from app.core.circuit_breaker import CircuitBreakerRegistry, CircuitState
    from app.core.routing import load_route_registry

    class FakeRateResult:
        allowed = True
        current_requests = 1
        retry_after_ms = 0

    class FakeRateLimiter:
        async def check(self, **kwargs):
            return FakeRateResult()

    class ClosingStream(httpx.AsyncByteStream):
        def __init__(self):
            self.closed = False

        async def __aiter__(self):
            raise exc_type("boom")
            yield b""

        async def aclose(self):
            self.closed = True

    stream = ClosingStream()

    async def mock_send(self, request, **kwargs):
        return httpx.Response(status_code=200, stream=stream, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    registry = load_route_registry()
    breakers = CircuitBreakerRegistry(failure_threshold=1, recovery_timeout=0.01)
    route = registry.match("/api/products/items")
    breaker = breakers.get(route.upstream)
    gen = await breaker.allow_request()
    await breaker.record_failure(gen)
    await asyncio.sleep(0.02)

    api_key = create_api_key("client_123")
    app.state.route_registry = registry
    app.state.circuit_breakers = breakers
    app.state.rate_limiter = FakeRateLimiter()
    app.state.max_request_body_bytes = 1024
    app.state.max_response_body_bytes = 1024
    app.state.http_client = httpx.AsyncClient()

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/products/items",
        "raw_path": b"/api/products/items",
        "query_string": b"",
        "headers": [(b"x-api-key", api_key.encode("latin-1"))],
        "app": app,
        "state": {"request_id": "req-cancel-test"},
    }

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    request = StarletteRequest(scope, receive)

    try:
        with pytest.raises(exc_type):
            await gateway(request, "products/items")

        assert stream.closed is True
        assert breaker.state == CircuitState.HALF_OPEN
        assert breaker.probe_in_progress is False
        assert breaker.failure_count == 1
    finally:
        await app.state.http_client.aclose()


def test_security_headers_override_conflicting_upstream_headers(client, monkeypatch):
    async def mock_send(self, request, **kwargs):
        return httpx.Response(
            status_code=503,
            headers=[
                ("x-content-type-options", "invalid"),
                ("x-frame-options", "ALLOWALL"),
                ("cache-control", "public, max-age=3600"),
                ("cache-control", "immutable"),
                ("x-request-id", "spoofed-upstream-id"),
                ("x-ratelimit-limit", "999999"),
                ("x-ratelimit-remaining", "999999"),
            ],
            stream=MockStream(),
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    response = client.get(
        "/api/products/items",
        headers={"X-Request-ID": "gateway-req-42"},
    )

    assert response.status_code == 503
    assert response.headers.get_list("x-content-type-options") == ["nosniff"]
    assert response.headers.get_list("x-frame-options") == ["DENY"]
    assert response.headers.get_list("cache-control") == ["no-store"]
    assert response.headers.get_list("x-request-id") == ["gateway-req-42"]
    assert response.headers.get_list("x-ratelimit-limit") == ["5"]
    assert response.headers.get_list("x-ratelimit-remaining") == ["4"]


def test_filter_response_headers_strips_gateway_owned_headers():
    headers = httpx.Headers({
        "X-Request-ID": "upstream-id",
        "X-RateLimit-Limit": "999",
        "X-RateLimit-Remaining": "999",
        "X-Content-Type-Options": "unsafe",
        "X-Frame-Options": "ALLOWALL",
        "Content-Type": "application/json",
    })

    filtered = {
        name.decode("latin-1").lower(): value.decode("latin-1")
        for name, value in filter_response_headers(headers)
    }

    assert "x-request-id" not in filtered
    assert "x-ratelimit-limit" not in filtered
    assert "x-ratelimit-remaining" not in filtered
    assert "x-content-type-options" not in filtered
    assert "x-frame-options" not in filtered
    assert filtered["content-type"] == "application/json"


def test_filter_request_headers_strips_all_x_forwarded_headers():
    headers = httpx.Headers({
        "Forwarded": "for=1.2.3.4;proto=https",
        "X-Real-IP": "1.2.3.4",
        "X-Forwarded-For": "1.2.3.4",
        "X-Forwarded-Host": "evil.example",
        "X-Forwarded-Proto": "https",
        "X-Forwarded-Port": "443",
        "X-Forwarded-Prefix": "/admin",
        "X-Forwarded-Server": "proxy.local",
        "X-Forwarded-User": "admin",
        "X-Forwarded-Client-Cert": "Hash=abc",
        "X-Custom-App": "allowed",
    })

    filtered = {
        name.decode("latin-1").lower(): value.decode("latin-1")
        for name, value in filter_request_headers(headers)
    }

    assert "forwarded" not in filtered
    assert "x-real-ip" not in filtered
    assert not any(name.startswith("x-forwarded-") for name in filtered)
    assert filtered["x-custom-app"] == "allowed"


def test_proxy_strips_arbitrary_x_forwarded_headers(client, monkeypatch):
    captured = {}

    async def mock_send(self, request, **kwargs):
        captured["headers"] = request.headers
        return httpx.Response(
            status_code=200,
            stream=MockStream(),
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    response = client.get(
        "/api/products/items",
        headers={
            "X-Forwarded-For": "203.0.113.10",
            "X-Forwarded-Host": "attacker.example",
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Port": "8443",
            "X-Forwarded-Prefix": "/internal",
            "X-Forwarded-User": "root",
            "Forwarded": "for=203.0.113.10",
            "X-Real-IP": "203.0.113.10",
            "X-Custom-Trace": "keep-me",
        },
    )

    assert response.status_code == 200
    assert "forwarded" not in captured["headers"]
    assert "x-real-ip" not in captured["headers"]
    assert not any(
        name.lower().startswith("x-forwarded-")
        for name in captured["headers"]
    )
    assert captured["headers"]["x-custom-trace"] == "keep-me"


@pytest.mark.asyncio
async def test_half_open_probe_released_when_build_request_raises(monkeypatch):
    from starlette.requests import Request as StarletteRequest

    from app.api.gateway import gateway
    from app.core.circuit_breaker import CircuitBreakerRegistry, CircuitState
    from app.core.routing import load_route_registry

    class FakeRateResult:
        allowed = True
        current_requests = 1
        retry_after_ms = 0

    class FakeRateLimiter:
        async def check(self, **kwargs):
            return FakeRateResult()

    def failing_build_request(self, *args, **kwargs):
        raise RuntimeError("build_request failed")

    monkeypatch.setattr(httpx.AsyncClient, "build_request", failing_build_request)

    registry = load_route_registry()
    breakers = CircuitBreakerRegistry(failure_threshold=1, recovery_timeout=0.01)
    route = registry.match("/api/products/items")
    breaker = breakers.get(route.upstream)
    gen = await breaker.allow_request()
    await breaker.record_failure(gen)
    await asyncio.sleep(0.02)

    api_key = create_api_key("client_123")
    app.state.route_registry = registry
    app.state.circuit_breakers = breakers
    app.state.rate_limiter = FakeRateLimiter()
    app.state.max_request_body_bytes = 1024
    app.state.max_response_body_bytes = 1024
    app.state.http_client = httpx.AsyncClient()

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/products/items",
        "raw_path": b"/api/products/items",
        "query_string": b"",
        "headers": [(b"x-api-key", api_key.encode("latin-1"))],
        "app": app,
        "state": {"request_id": "req-build-fail"},
    }

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    request = StarletteRequest(scope, receive)

    try:
        with pytest.raises(RuntimeError, match="build_request failed"):
            await gateway(request, "products/items")

        assert breaker.state == CircuitState.HALF_OPEN
        assert breaker.probe_in_progress is False
        assert breaker.failure_count == 1
    finally:
        await app.state.http_client.aclose()


@pytest.mark.asyncio
async def test_gateway_late_success_from_old_generation_does_not_close_open_circuit(
    monkeypatch,
):
    from starlette.requests import Request as StarletteRequest

    from app.api.gateway import gateway
    from app.core.circuit_breaker import CircuitBreakerRegistry, CircuitState
    from app.core.routing import load_route_registry

    class FakeRateResult:
        allowed = True
        current_requests = 1
        retry_after_ms = 0

    class FakeRateLimiter:
        async def check(self, **kwargs):
            return FakeRateResult()

    entered_slow = asyncio.Event()
    release_slow = asyncio.Event()

    async def mock_send(self, request, **kwargs):
        if request.url.path == "/slow":
            entered_slow.set()
            await release_slow.wait()
            return httpx.Response(status_code=200, stream=MockStream(), request=request)
        return httpx.Response(status_code=500, stream=MockStream(), request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    registry = load_route_registry()
    breakers = CircuitBreakerRegistry(failure_threshold=1, recovery_timeout=10.0)
    route = registry.match("/api/products/slow")
    breaker = breakers.get(route.upstream)

    api_key = create_api_key("client_123")
    app.state.route_registry = registry
    app.state.circuit_breakers = breakers
    app.state.rate_limiter = FakeRateLimiter()
    app.state.max_request_body_bytes = 1024
    app.state.max_response_body_bytes = 1024
    app.state.http_client = httpx.AsyncClient()

    def make_request(path: str, req_id: str) -> StarletteRequest:
        scope = {
            "type": "http",
            "method": "GET",
            "path": path,
            "raw_path": path.encode("latin-1"),
            "query_string": b"",
            "headers": [(b"x-api-key", api_key.encode("latin-1"))],
            "app": app,
            "state": {"request_id": req_id},
        }

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        return StarletteRequest(scope, receive)

    try:
        # Admitted while CLOSED under generation 0, paused in flight.
        slow_task = asyncio.create_task(
            gateway(make_request("/api/products/slow", "req-slow"), "products/slow")
        )
        await asyncio.wait_for(entered_slow.wait(), timeout=2.0)

        # Failing request opens the circuit and advances generation.
        fail_resp = await gateway(
            make_request("/api/products/fail", "req-fail"),
            "products/fail",
        )
        assert fail_resp.status_code == 500
        assert breaker.state == CircuitState.OPEN
        open_gen = breaker.generation
        assert open_gen > 0

        # Slow request now completes with 200; must NOT close the OPEN circuit.
        release_slow.set()
        slow_resp = await asyncio.wait_for(slow_task, timeout=2.0)
        assert slow_resp.status_code == 200
        assert breaker.state == CircuitState.OPEN
        assert breaker.generation == open_gen
        assert breaker.failure_count == 1
    finally:
        release_slow.set()
        await app.state.http_client.aclose()
