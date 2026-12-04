import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.gateway import (
    filter_request_headers,
    filter_response_headers,
)
from app.main import app


class MockStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b'{"message": "upstream reached"}'

    async def aclose(self):
        pass


@pytest.fixture
def client():
    with TestClient(app) as test_client:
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


def test_request_headers_remove_hop_by_hop_and_reserved_headers():
    headers = httpx.Headers({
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