
import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.identity import API_KEYS, create_api_key
from app.main import app


@pytest.fixture(autouse=True)
def reset_api_keys():
    API_KEYS.clear()
    yield
    API_KEYS.clear()


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def valid_api_key():
    return create_api_key("client_123")


class MockStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b'{"client_id": "client_123"}'

    async def aclose(self):
        pass


def test_valid_api_key(client, monkeypatch, valid_api_key):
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
        headers={"X-API-Key": valid_api_key},
    )

    assert response.status_code == 200


def test_missing_api_key(client):
    response = client.get("/api/auth/users")

    assert response.status_code == 401


def test_invalid_api_key(client):
    response = client.get(
        "/api/auth/users",
        headers={"X-API-Key": "invalid_key"},
    )

    assert response.status_code == 401


def test_revoked_api_key(client, valid_api_key):
    from app.core.identity import revoke_api_key

    assert revoke_api_key(valid_api_key) is True

    response = client.get(
        "/api/auth/users",
        headers={"X-API-Key": valid_api_key},
    )

    assert response.status_code == 401


def test_client_id_header_cannot_authenticate(client):
    response = client.get(
        "/api/auth/users",
        headers={"X-Client-ID": "client_123"},
    )

    assert response.status_code == 401


def test_api_keys_are_unique():
    key_1 = create_api_key("client_123")
    key_2 = create_api_key("client_456")

    assert key_1 != key_2
    assert len(API_KEYS) == 2


def test_api_key_is_not_stored_in_plaintext():
    api_key = create_api_key("client_123")

    assert api_key not in API_KEYS
    assert len(API_KEYS) == 1


def test_api_key_is_associated_with_correct_client():
    api_key = create_api_key("client_456")

    from app.core.identity import _hash_api_key

    key_hash = _hash_api_key(api_key)

    assert API_KEYS[key_hash].client_id == "client_456"


def test_revoking_unknown_api_key_returns_false():
    from app.core.identity import revoke_api_key

    assert revoke_api_key("unknown_key") is False


def test_empty_client_id_cannot_create_api_key():
    with pytest.raises(ValueError):
        create_api_key("")