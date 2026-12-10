import httpx
import pytest
from fastapi.testclient import TestClient
from redis import Redis as SyncRedis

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


@pytest.fixture(autouse=True)
def reset_rate_limit_state():
    redis = SyncRedis.from_url("redis://localhost:6379/0")

    redis.delete("rate_limit:client_123")
    redis.delete("rate_limit:client_456")

    yield

    redis.delete("rate_limit:client_123")
    redis.delete("rate_limit:client_456")
    redis.close()


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        api_key = create_api_key("client_123")

        test_client.headers["X-API-Key"] = api_key

        yield test_client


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
    for _ in range(5):
        await breaker.record_failure()

    async def mock_send(self, request, **kwargs):
        pytest.fail("Open circuit must not contact upstream")

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    response = client.get("/api/products/items/42")

    assert response.status_code == 503
    assert response.json()["detail"] == (
        "Upstream circuit breaker is open"
    )
