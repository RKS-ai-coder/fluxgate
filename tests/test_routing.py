import pytest
from pydantic import ValidationError

from app.core.routing import (
    RouteConfig,
    RouteRegistry,
    RoutingConfig,
)


@pytest.fixture
def registry():
    routes = [
        RouteConfig(
            prefix="/api",
            upstream="http://localhost:8000",
        ),
        RouteConfig(
            prefix="/api/auth",
            upstream="http://localhost:8001",
        ),
        RouteConfig(
            prefix="/api/billing",
            upstream="http://localhost:8002",
        ),
    ]
    return RouteRegistry(routes)


def test_matches_correct_upstream(registry):
    route = registry.match("/api/auth/users")
    assert route is not None
    assert route.upstream == "http://localhost:8001"


def test_longest_prefix_wins(registry):
    route = registry.match("/api/auth/users")
    assert route is not None
    assert route.prefix == "/api/auth"


def test_prefix_boundary_is_respected(registry):
    route = registry.match("/api/authorize")
    assert route is not None
    assert route.prefix == "/api"


def test_unknown_route(registry):
    assert registry.match("/unknown/path") is None


def test_resolves_upstream_url(registry):
    result = registry.resolve(
        "/api/billing/invoices",
        "page=2",
    )
    assert result == "http://localhost:8002/invoices?page=2"


def test_exact_prefix_resolution(registry):
    assert registry.resolve("/api/auth") == "http://localhost:8001/"


@pytest.mark.parametrize(
    "prefix",
    [
        "api/auth",
        "/api/auth/",
        "/api//auth",
        "/api/../admin",
        "/api/auth?admin=true",
    ],
)
def test_rejects_invalid_prefix(prefix):
    with pytest.raises(ValidationError):
        RouteConfig(
            prefix=prefix,
            upstream="http://localhost:8001",
        )


@pytest.mark.parametrize(
    "upstream",
    [
        "ftp://localhost:8001",
        "not-a-url",
        "http://user:password@localhost:8001",
        "http://localhost:8001/internal",
        "http://localhost:8001?target=evil",
    ],
)
def test_rejects_invalid_upstream(upstream):
    with pytest.raises(ValidationError):
        RouteConfig(
            prefix="/api/auth",
            upstream=upstream,
        )


def test_rejects_duplicate_prefixes():
    route = RouteConfig(
        prefix="/api/auth",
        upstream="http://localhost:8001",
    )

    with pytest.raises(ValidationError):
        RoutingConfig(routes=[route, route])


def test_route_has_required_permissions():
    route = RouteConfig(
        prefix="/api/auth",
        upstream="http://localhost:8001",
        required_permissions=["auth:read"],
    )

    assert route.required_permissions == ["auth:read"]


def test_route_permissions_default_to_empty():
    route = RouteConfig(
        prefix="/api/auth",
        upstream="http://localhost:8001",
    )

    assert route.required_permissions == []


def test_route_rejects_empty_permission():
    with pytest.raises(ValidationError):
        RouteConfig(
            prefix="/api/auth",
            upstream="http://localhost:8001",
            required_permissions=[""],
        )


def test_route_rejects_duplicate_permissions():
    with pytest.raises(ValidationError):
        RouteConfig(
            prefix="/api/auth",
            upstream="http://localhost:8001",
            required_permissions=["auth:read", "auth:read"],
        )


def test_load_route_registry_uses_default_when_env_unset(monkeypatch):
    from app.core.routing import load_route_registry

    monkeypatch.delenv("ROUTES_CONFIG_PATH", raising=False)
    registry = load_route_registry()

    route = registry.match("/api/products/items")
    assert route is not None
    assert route.upstream == "http://localhost:8003"


def test_load_route_registry_respects_env_override(monkeypatch, tmp_path):
    from app.core.routing import load_route_registry

    config_file = tmp_path / "custom_routes.yaml"
    config_file.write_text(
        """
routes:
  - prefix: /api/orders
    upstream: http://upstream-orders:9000
    required_permissions:
      - orders:read
""",
        encoding="utf-8",
    )

    monkeypatch.setenv("ROUTES_CONFIG_PATH", str(config_file))
    registry = load_route_registry()

    assert registry.match("/api/products/items") is None
    route = registry.match("/api/orders/123")
    assert route is not None
    assert route.upstream == "http://upstream-orders:9000"
    assert route.required_permissions == ["orders:read"]
