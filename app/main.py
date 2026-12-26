import os
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from prometheus_client import make_asgi_app

from app.api.gateway import load_body_limits
from app.api.gateway import router as gateway_router
from app.api.health import router as health_router
from app.core.circuit_breaker import CircuitBreakerRegistry
from app.core.identity import load_api_keys_from_env
from app.core.jwt import load_jwt_config
from app.core.rate_limiter import RedisRateLimiter
from app.core.redis_client import create_redis_client
from app.core.routing import load_route_registry
from app.observability.logging import configure_logging
from app.observability.middleware import RequestLoggingMiddleware


def _parse_bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw == "":
        return default

    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False

    raise ValueError(f"{name} must be a boolean value")


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.route_registry = load_route_registry()
    app.state.jwt_config = load_jwt_config()
    load_api_keys_from_env()
    (
        app.state.max_request_body_bytes,
        app.state.max_response_body_bytes,
    ) = load_body_limits()
    app.state.redis = create_redis_client()

    app.state.rate_limiter = RedisRateLimiter(app.state.redis)
    app.state.circuit_breakers = CircuitBreakerRegistry(
        failure_threshold=5,
        recovery_timeout=30.0,
    )
    await app.state.rate_limiter.initialize()

    timeout = httpx.Timeout(
        connect=5.0,
        read=20.0,
        write=10.0,
        pool=5.0,
    )

    limits = httpx.Limits(
        max_connections=100,
        max_keepalive_connections=20,
        keepalive_expiry=5.0,
    )

    app.state.http_client = httpx.AsyncClient(
        timeout=timeout,
        limits=limits,
        follow_redirects=False,
    )

    try:
        yield
    finally:
        await app.state.http_client.aclose()
        await app.state.redis.aclose()


def create_app() -> FastAPI:
    configure_logging()

    enable_docs = _parse_bool_env("FLUXGATE_ENABLE_DOCS", default=True)
    enable_metrics = _parse_bool_env("FLUXGATE_ENABLE_METRICS", default=True)

    application = FastAPI(
        title="FluxGate",
        description="A distributed API gateway and rate limiter",
        version="0.1.0",
        lifespan=lifespan,
        docs_url="/docs" if enable_docs else None,
        redoc_url="/redoc" if enable_docs else None,
        openapi_url="/openapi.json" if enable_docs else None,
    )

    if enable_metrics:
        application.mount("/metrics", make_asgi_app())

    application.add_middleware(RequestLoggingMiddleware)
    application.include_router(health_router)
    application.include_router(gateway_router)

    return application


app = create_app()

