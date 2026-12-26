import time

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app.core.identity import API_KEYS, create_api_key
from app.core.jwt import JWTConfig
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


def test_jwt_authorization_header_is_stripped_before_forwarding(
    jwt_client, create_token, monkeypatch
):
    captured = {}

    async def mock_send(self, request, **kwargs):
        captured["headers"] = request.headers
        return httpx.Response(
            status_code=200,
            stream=MockStream(),
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    token = create_token({"permissions": ["auth:read"]})

    response = jwt_client.get(
        "/api/auth/users",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert "authorization" not in captured["headers"]


def test_load_api_keys_from_env_unset_is_noop(monkeypatch):
    from app.core.identity import load_api_keys_from_env

    monkeypatch.delenv("FLUXGATE_API_KEYS", raising=False)

    assert load_api_keys_from_env() == 0
    assert API_KEYS == {}


def test_load_api_keys_from_env_empty_is_noop(monkeypatch):
    from app.core.identity import load_api_keys_from_env

    monkeypatch.setenv("FLUXGATE_API_KEYS", "")

    assert load_api_keys_from_env() == 0
    assert API_KEYS == {}


def test_load_api_keys_from_env_loads_and_authenticates(monkeypatch):
    import json

    from app.core.identity import _hash_api_key

    raw_key = "ephemeral-bootstrap-test-key"
    key_hash = _hash_api_key(raw_key).upper()
    monkeypatch.setenv(
        "FLUXGATE_API_KEYS",
        json.dumps({key_hash: "client_123"}),
    )

    async def mock_send(self, request, **kwargs):
        return httpx.Response(
            status_code=200,
            stream=MockStream(),
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", mock_send)

    with TestClient(app) as test_client:
        assert key_hash.lower() in API_KEYS
        assert raw_key not in API_KEYS
        response = test_client.get(
            "/api/auth/users",
            headers={"X-API-Key": raw_key},
        )

    assert response.status_code == 200


@pytest.mark.parametrize(
    ("bad_value", "secret_fragment"),
    [
        ("{not-json-secret-value", "not-json-secret-value"),
        ('["plaintext-secret-key"]', "plaintext-secret-key"),
        ('{"not-a-sha256-digest": "client_123"}', "not-a-sha256-digest"),
        (
            '{"' + "a" * 64 + '": ""}',
            "a" * 64,
        ),
        (
            '{"' + "b" * 64 + '": " client_123 "}',
            "b" * 64,
        ),
        (
            '{"' + "c" * 64 + '": 123}',
            "c" * 64,
        ),
        (
            '{"' + "d" * 64 + '": "client_123", "' + "d" * 64 + '": "client_456"}',
            "d" * 64,
        ),
        (
            '{"' + "e" * 64 + '": "client_123", "' + "E" * 64 + '": "client_456"}',
            "e" * 64,
        ),
    ],
)
def test_load_api_keys_from_env_rejects_invalid_config_without_leaking_values(
    monkeypatch,
    bad_value,
    secret_fragment,
):
    from app.core.identity import load_api_keys_from_env

    monkeypatch.setenv("FLUXGATE_API_KEYS", bad_value)

    with pytest.raises((RuntimeError, TypeError)) as exc_info:
        load_api_keys_from_env()

    assert secret_fragment not in str(exc_info.value)
    assert secret_fragment.upper() not in str(exc_info.value)
    assert API_KEYS == {}


def test_load_api_keys_from_env_is_atomic_on_partial_failure(monkeypatch):
    import json

    from app.core.identity import load_api_keys_from_env

    valid_hash = "a" * 64
    monkeypatch.setenv(
        "FLUXGATE_API_KEYS",
        json.dumps(
            {
                valid_hash: "client_123",
                "invalid-hash": "client_456",
            }
        ),
    )

    with pytest.raises(RuntimeError):
        load_api_keys_from_env()

    assert API_KEYS == {}


def test_load_api_keys_from_env_replaces_existing_registry_atomically(monkeypatch):
    import json

    from fastapi import HTTPException

    from app.core.identity import (
        _authenticate_api_key,
        _hash_api_key,
        load_api_keys_from_env,
    )

    old_key = "old-api-key-to-remove"
    new_key = "new-api-key-to-keep"
    old_hash = _hash_api_key(old_key)
    new_hash = _hash_api_key(new_key)

    monkeypatch.setenv("FLUXGATE_API_KEYS", json.dumps({old_hash: "client_123"}))
    assert load_api_keys_from_env() == 1
    assert _authenticate_api_key(old_key) == "client_123"

    # Reload with a new mapping: old key must no longer be active.
    monkeypatch.setenv("FLUXGATE_API_KEYS", json.dumps({new_hash: "client_456"}))
    assert load_api_keys_from_env() == 1
    assert old_hash not in API_KEYS
    assert new_hash in API_KEYS
    assert _authenticate_api_key(new_key) == "client_456"
    with pytest.raises(HTTPException) as exc_info:
        _authenticate_api_key(old_key)
    assert exc_info.value.status_code == 401


def test_load_api_keys_from_env_invalid_reload_preserves_existing_registry(monkeypatch):
    import json

    from app.core.identity import (
        _authenticate_api_key,
        _hash_api_key,
        load_api_keys_from_env,
    )

    existing_key = "existing-valid-api-key"
    existing_hash = _hash_api_key(existing_key)
    new_valid_hash = "f" * 64

    monkeypatch.setenv("FLUXGATE_API_KEYS", json.dumps({existing_hash: "client_123"}))
    assert load_api_keys_from_env() == 1

    # Invalid reload containing one valid entry and one invalid entry must leave registry unchanged.
    monkeypatch.setenv(
        "FLUXGATE_API_KEYS",
        json.dumps({new_valid_hash: "client_456", "bad-hash": "client_123"}),
    )
    with pytest.raises(RuntimeError):
        load_api_keys_from_env()

    assert list(API_KEYS.keys()) == [existing_hash]
    assert new_valid_hash not in API_KEYS
    assert _authenticate_api_key(existing_key) == "client_123"


def test_load_api_keys_from_env_empty_object_clears_registry(monkeypatch):
    import json

    from app.core.identity import _hash_api_key, load_api_keys_from_env

    existing_hash = _hash_api_key("key-before-empty-reload")
    monkeypatch.setenv("FLUXGATE_API_KEYS", json.dumps({existing_hash: "client_123"}))
    assert load_api_keys_from_env() == 1

    monkeypatch.setenv("FLUXGATE_API_KEYS", "{}")
    assert load_api_keys_from_env() == 0
    assert API_KEYS == {}


def test_load_api_keys_from_env_preserves_dict_reference_and_validates_outside_lock(
    monkeypatch,
):
    import json

    from app.core import identity

    original_id = id(identity.API_KEYS)
    original_parser = identity._parse_json_object_no_duplicates
    lock_states_during_parse: list[bool] = []

    def spying_parser(pairs):
        lock_states_during_parse.append(identity._API_KEYS_LOCK.locked())
        return original_parser(pairs)

    monkeypatch.setattr(identity, "_parse_json_object_no_duplicates", spying_parser)
    key_hash = identity._hash_api_key("reference-check-key")
    monkeypatch.setenv("FLUXGATE_API_KEYS", json.dumps({key_hash: "client_123"}))

    assert identity.load_api_keys_from_env() == 1
    assert id(identity.API_KEYS) == original_id
    assert lock_states_during_parse == [False]


def test_authenticate_waits_for_registry_replacement_lock():
    import threading

    from fastapi import HTTPException

    from app.core import identity

    new_key = "post-reload-key"
    new_hash = identity._hash_api_key(new_key)

    entered_reader = threading.Event()
    auth_done = threading.Event()
    results: list[str] = []
    errors: list[Exception] = []

    def reader():
        entered_reader.set()
        try:
            results.append(identity._authenticate_api_key(new_key))
        except (HTTPException, RuntimeError) as exc:
            errors.append(exc)
        finally:
            auth_done.set()

    with identity._API_KEYS_LOCK:
        # Simulate the mid-replacement state right after clear() and before update().
        identity.API_KEYS.clear()
        thread = threading.Thread(target=reader)
        thread.start()
        assert entered_reader.wait(timeout=2.0)
        # Reader must remain blocked while writer holds the lock.
        assert not auth_done.wait(timeout=0.05)
        identity.API_KEYS.update({new_hash: identity.ApiKeyRecord(client_id="client_456")})

    thread.join(timeout=2.0)
    assert auth_done.is_set()
    assert errors == []
    assert results == ["client_456"]


def test_concurrent_authentication_during_reload_never_sees_partial_registry(
    monkeypatch,
):
    import json
    import threading

    from fastapi import HTTPException

    from app.core import identity

    keep_key = "shared-key-always-present"
    old_key = "old-only-key"
    new_key = "new-only-key"

    keep_hash = identity._hash_api_key(keep_key)
    old_hash = identity._hash_api_key(old_key)
    new_hash = identity._hash_api_key(new_key)

    config_a = json.dumps({keep_hash: "client_123", old_hash: "client_123"})
    config_b = json.dumps({keep_hash: "client_123", new_hash: "client_456"})

    monkeypatch.setenv("FLUXGATE_API_KEYS", config_a)
    assert identity.load_api_keys_from_env() == 2

    iterations = 100
    num_readers = 4
    barrier = threading.Barrier(num_readers + 1)
    stop_event = threading.Event()
    errors: list[Exception] = []

    def writer():
        try:
            barrier.wait(timeout=5.0)
            for idx in range(iterations):
                monkeypatch.setenv(
                    "FLUXGATE_API_KEYS",
                    config_b if idx % 2 == 0 else config_a,
                )
                identity.load_api_keys_from_env()
        except (RuntimeError, ValueError, TypeError, threading.BrokenBarrierError) as exc:
            errors.append(exc)
        finally:
            stop_event.set()

    def reader():
        try:
            barrier.wait(timeout=5.0)
            while not stop_event.is_set():
                # keep_key exists in both complete registries; seeing 401 would mean
                # a reader observed an empty or partially replaced registry.
                assert identity._authenticate_api_key(keep_key) == "client_123"
        except (HTTPException, AssertionError, RuntimeError, threading.BrokenBarrierError) as exc:
            errors.append(exc)

    threads = [threading.Thread(target=writer)]
    threads.extend(threading.Thread(target=reader) for _ in range(num_readers))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5.0)
        assert not thread.is_alive()

    assert errors == []
