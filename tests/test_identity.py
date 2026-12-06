import time

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app.core.identity import API_KEYS, create_api_key
from app.core.jwt import JWTConfig
from app.core.authorization import CLIENT_PERMISSIONS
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


@pytest.fixture
def jwt_environment():
    private_key = rsa.generate_private_key(
        public_exponent=65537,
        key_size=2048,
    )

    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )

    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )

    config = JWTConfig(
        public_key=public_pem.decode("utf-8"),
        issuer="authcore",
        audience="fluxgate",
    )

    return private_pem, config


@pytest.fixture
def jwt_client(client, jwt_environment):
    _, config = jwt_environment
    app.state.jwt_config = config
    return client


@pytest.fixture
def create_token(jwt_environment):
    private_pem, _ = jwt_environment

    def _create_token(overrides=None):
        now = int(time.time())

        claims = {
            "sub": "user_123",
            "client_id": "client_123",
            "iss": "authcore",
            "aud": "fluxgate",
            "iat": now,
            "exp": now + 3600,
            "permissions": ["auth:read"],
        }

        if overrides:
            claims.update(overrides)

        return jwt.encode(
            claims,
            private_pem,
            algorithm="RS256",
        )

    return _create_token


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


def test_valid_jwt(jwt_client, create_token, monkeypatch):
    async def mock_send(self, request, **kwargs):
        return httpx.Response(
            status_code=200,
            stream=MockStream(),
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    token = create_token()

    response = jwt_client.get(
        "/api/auth/users",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200


def test_invalid_jwt_signature(jwt_client, jwt_environment):
    private_key = rsa.generate_private_key(
        public_exponent=65537,
        key_size=2048,
    )

    wrong_private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )

    now = int(time.time())
    token = jwt.encode(
        {
            "sub": "user_123",
            "client_id": "client_123",
            "iss": "authcore",
            "aud": "fluxgate",
            "iat": now,
            "exp": now + 3600,
        },
        wrong_private_pem,
        algorithm="RS256",
    )

    response = jwt_client.get(
        "/api/auth/users",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 401


def test_expired_jwt(jwt_client, create_token):
    token = create_token({
        "exp": int(time.time()) - 3600,
    })

    response = jwt_client.get(
        "/api/auth/users",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 401


def test_wrong_jwt_issuer(jwt_client, create_token):
    token = create_token({"iss": "wrong-issuer"})

    response = jwt_client.get(
        "/api/auth/users",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 401


def test_wrong_jwt_audience(jwt_client, create_token):
    token = create_token({"aud": "another-service"})

    response = jwt_client.get(
        "/api/auth/users",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 401


def test_jwt_missing_required_claim(jwt_client, create_token):
    token = create_token({"sub": None})

    response = jwt_client.get(
        "/api/auth/users",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 401


def test_jwt_unsupported_algorithm(jwt_client):
    now = int(time.time())

    token = jwt.encode(
        {
            "sub": "user_123",
            "client_id": "client_123",
            "iss": "authcore",
            "aud": "fluxgate",
            "iat": now,
            "exp": now + 3600,
        },
        "test-secret",
        algorithm="HS256",
    )

    response = jwt_client.get(
        "/api/auth/users",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 401


def test_both_authentication_methods_rejected(
    jwt_client,
    create_token,
    valid_api_key,
):
    token = create_token()

    response = jwt_client.get(
        "/api/auth/users",
        headers={
            "X-API-Key": valid_api_key,
            "Authorization": f"Bearer {token}",
        },
    )

    assert response.status_code == 401



def test_jwt_with_required_permission_can_access_route(
    jwt_client, create_token, monkeypatch
):
    async def mock_send(self, request, **kwargs):
        return httpx.Response(
            status_code=200,
            stream=MockStream(),
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    token = create_token({"permissions": ["products:read"]})

    response = jwt_client.get(
        "/api/products/items/42",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200


def test_jwt_without_required_permission_gets_403(
    jwt_client, create_token, monkeypatch
):
    async def mock_send(self, request, **kwargs):
        pytest.fail("Unauthorized request reached upstream")

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    token = create_token({"permissions": ["auth:read"]})

    response = jwt_client.get(
        "/api/products/items/42",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 403
    assert response.json()["detail"] == (
        "Insufficient permissions to access this route"
    )


def test_forged_permissions_header_cannot_grant_access(
    jwt_client, create_token, monkeypatch
):
    async def mock_send(self, request, **kwargs):
        pytest.fail("Unauthorized request reached upstream")

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    token = create_token({"permissions": ["auth:read"]})

    response = jwt_client.get(
        "/api/products/items/42",
        headers={
            "Authorization": f"Bearer {token}",
            "X-Permissions": "products:read",
        },
    )

    assert response.status_code == 403
