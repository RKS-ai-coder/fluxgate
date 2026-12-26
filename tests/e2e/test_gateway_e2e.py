import os
import time
from pathlib import Path

import httpx
import jwt
import pytest

pytestmark = pytest.mark.e2e


@pytest.fixture(scope="module")
def e2e_config():
    base_url = os.getenv("FLUXGATE_E2E_URL", "http://localhost:8080").rstrip("/")
    client_123_key = os.getenv("FLUXGATE_E2E_CLIENT_123_KEY")
    client_456_key = os.getenv("FLUXGATE_E2E_CLIENT_456_KEY")

    if not client_123_key or not client_456_key:
        pytest.skip(
            "Set FLUXGATE_E2E_CLIENT_123_KEY and FLUXGATE_E2E_CLIENT_456_KEY "
            "to run E2E tests against Docker Compose"
        )

    return {
        "base_url": base_url,
        "client_123_key": client_123_key,
        "client_456_key": client_456_key,
        "jwt_private_key_path": os.getenv("FLUXGATE_E2E_JWT_PRIVATE_KEY_PATH"),
    }


@pytest.fixture
def http_client(e2e_config):
    with httpx.Client(base_url=e2e_config["base_url"], timeout=10.0) as client:
        yield client


def test_health_ready_docs_and_metrics_hardened(http_client):
    health = http_client.get("/health")
    assert health.status_code == 200
    assert health.json() == {"status": "healthy"}
    assert health.headers.get("x-request-id")
    assert health.headers["x-content-type-options"] == "nosniff"
    assert health.headers["x-frame-options"] == "DENY"

    ready = http_client.get("/ready")
    assert ready.status_code == 200
    assert ready.json() == {
        "status": "ready",
        "dependencies": {"redis": "healthy"},
    }

    for disabled_path in ("/docs", "/redoc", "/openapi.json", "/metrics/", "/metrics"):
        response = http_client.get(disabled_path)
        assert response.status_code == 404


def test_authentication_failures(http_client):
    missing = http_client.get("/api/products/items")
    assert missing.status_code == 401
    assert missing.headers["cache-control"] == "no-store"
    assert missing.headers["x-content-type-options"] == "nosniff"
    assert missing.headers["x-frame-options"] == "DENY"

    assert (
        http_client.get(
            "/api/products/items",
            headers={"X-API-Key": "definitely-invalid-key"},
        ).status_code
        == 401
    )
    assert (
        http_client.get(
            "/api/products/items",
            headers={"X-Client-ID": "client_123"},
        ).status_code
        == 401
    )


def test_proxy_routes_to_real_upstreams(http_client, e2e_config):
    headers = {"X-API-Key": e2e_config["client_123_key"]}

    for prefix, expected_service in [
        ("/api/auth/users", "auth"),
        ("/api/billing/invoices", "billing"),
        ("/api/products/items/42", "products"),
    ]:
        response = http_client.get(prefix, headers=headers)
        assert response.status_code == 200
        payload = response.json()
        assert payload["service"] == expected_service
        assert response.headers["x-upstream-service"] == expected_service
        assert response.headers["x-ratelimit-limit"] == "5"


def test_proxy_methods_body_query_and_header_filtering(http_client, e2e_config):
    response = http_client.post(
        "/api/products/items/99?active=true&limit=10",
        content=b'{"name":"widget"}',
        headers={
            "X-API-Key": e2e_config["client_123_key"],
            "Content-Type": "application/json",
            "X-Request-ID": "e2e-req-123",
            "X-Client-ID": "spoofed_client",
            "X-Tenant-ID": "spoofed_tenant",
            "X-User-ID": "spoofed_user",
            "X-Roles": "admin",
            "X-Permissions": "all:write",
            "X-Authenticated-User": "admin",
            "X-Authenticated-Tenant": "root",
            "Forwarded": "for=1.2.3.4",
            "X-Forwarded-For": "1.2.3.4",
            "X-Forwarded-Host": "evil.example",
            "X-Forwarded-Proto": "https",
            "X-Real-IP": "1.2.3.4",
        },
    )

    assert response.status_code == 200
    assert response.headers["x-request-id"] == "e2e-req-123"

    payload = response.json()
    assert payload["service"] == "products"
    assert payload["method"] == "POST"
    assert payload["path"] == "/items/99"
    assert payload["query"] == "active=true&limit=10"
    assert payload["body"] == '{"name":"widget"}'

    forwarded_headers = payload["headers"]
    assert forwarded_headers["x-request-id"] == "e2e-req-123"
    assert forwarded_headers["content-type"] == "application/json"

    for stripped in [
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
    ]:
        assert stripped not in forwarded_headers


def test_invalid_request_id_is_replaced(http_client, e2e_config):
    bad_id = "bad id with spaces!"
    response = http_client.get(
        "/api/products/items",
        headers={
            "X-API-Key": e2e_config["client_123_key"],
            "X-Request-ID": bad_id,
        },
    )

    assert response.status_code == 200
    assigned_id = response.headers["x-request-id"]
    assert assigned_id != bad_id
    assert response.json()["headers"]["x-request-id"] == assigned_id


def test_rbac_authorization_and_unknown_route(http_client, e2e_config):
    headers_456 = {"X-API-Key": e2e_config["client_456_key"]}

    allowed = http_client.get("/api/billing/invoices", headers=headers_456)
    assert allowed.status_code == 200

    denied = http_client.get(
        "/api/products/items",
        headers={**headers_456, "X-Permissions": "products:read"},
    )
    assert denied.status_code == 403
    assert denied.headers["cache-control"] == "no-store"

    not_found = http_client.get("/api/unknown/resource", headers=headers_456)
    assert not_found.status_code == 404


def test_path_traversal_and_oversized_request_rejected(http_client, e2e_config):
    headers = {"X-API-Key": e2e_config["client_456_key"]}

    for bad_path in (
        "/api/billing/%2e%2e/admin",
        "/api/billing/a%2fb",
        "/api/billing/a%5cb",
    ):
        response = http_client.get(bad_path, headers=headers)
        assert response.status_code == 400

    oversized = http_client.post(
        "/api/billing/invoices",
        headers=headers,
        content=b"x" * (1_048_576 + 1),
    )
    assert oversized.status_code == 413


def test_distributed_rate_limit_enforced_with_headers(http_client, e2e_config):
    headers = {"X-API-Key": e2e_config["client_123_key"]}

    for expected_remaining in [4, 3, 2, 1, 0]:
        response = http_client.get("/api/products/items", headers=headers)
        assert response.status_code == 200
        assert response.headers["x-ratelimit-limit"] == "5"
        assert response.headers["x-ratelimit-remaining"] == str(expected_remaining)

    blocked = http_client.get("/api/products/items", headers=headers)
    assert blocked.status_code == 429
    assert blocked.headers["cache-control"] == "no-store"
    assert blocked.headers["x-ratelimit-limit"] == "5"
    assert blocked.headers["x-ratelimit-remaining"] == "0"
    assert int(blocked.headers["retry-after"]) >= 1


def test_jwt_auth_strips_authorization_header(http_client, e2e_config):
    key_path = e2e_config["jwt_private_key_path"]
    if not key_path:
        pytest.skip("Set FLUXGATE_E2E_JWT_PRIVATE_KEY_PATH to run JWT E2E test")

    private_pem = Path(key_path).read_bytes()
    now = int(time.time())
    token = jwt.encode(
        {
            "sub": "e2e-user",
            "client_id": "client_456",
            "iss": "authcore",
            "aud": "fluxgate",
            "iat": now,
            "exp": now + 300,
            "permissions": ["billing:read"],
        },
        private_pem,
        algorithm="RS256",
    )

    response = http_client.get(
        "/api/billing/invoices",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    assert "authorization" not in response.json()["headers"]


def test_circuit_breaker_opens_for_failing_upstream_only(http_client, e2e_config):
    billing_headers = {"X-API-Key": e2e_config["client_456_key"]}
    products_headers = {"X-API-Key": e2e_config["client_123_key"]}

    for _ in range(5):
        response = http_client.get("/api/billing/status/500", headers=billing_headers)
        assert response.status_code == 500

    tripped = http_client.get("/api/billing/invoices", headers=billing_headers)
    assert tripped.status_code == 503
    assert tripped.headers["cache-control"] == "no-store"
    assert tripped.json()["detail"] == "Upstream circuit breaker is open"

    other_upstream = http_client.get("/api/products/items", headers=products_headers)
    assert other_upstream.status_code == 200
    assert other_upstream.json()["service"] == "products"
