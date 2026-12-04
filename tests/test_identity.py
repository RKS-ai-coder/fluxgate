import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


def test_valid_client_id(client, monkeypatch):

    class MockStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"client_id": "client_123"}'

        async def aclose(self):
            pass

    async def mock_send(self, request, **kwargs):
        return httpx.Response(
            status_code=200,
            headers={"content-type": "application/json"},
            stream=MockStream(),
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    response = client.get(
        "/api/auth/users",
        headers={"X-Client-ID": "client_123"},
    )

    assert response.status_code == 200
    assert response.json()["client_id"] == "client_123"


def test_missing_client_id(client):
    response = client.get("/api/auth/users")

    assert response.status_code == 401


def test_empty_client_id(client):
    response = client.get(
        "/api/auth/users",
        headers={"X-Client-ID": ""},
    )

    assert response.status_code == 401