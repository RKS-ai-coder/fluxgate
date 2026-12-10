from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from prometheus_client import make_asgi_app

from app.api.gateway import router as gateway_router
from app.api.health import router as health_router
from app.core.circuit_breaker import CircuitBreakerRegistry
from app.core.jwt import load_jwt_config
from app.core.rate_limiter import RedisRateLimiter
from app.core.redis_client import create_redis_client
from app.core.routing import load_route_registry
from app.observability.logging import configure_logging
from app.observability.middleware import RequestLoggingMiddleware


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.route_registry = load_route_registry()
    app.state.jwt_config = load_jwt_config()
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

configure_logging()

app = FastAPI(
    title="FluxGate",
    description="A distributed API gateway and rate limiter",
    version="0.1.0",
    lifespan=lifespan,
)

app.mount("/metrics", make_asgi_app())
app.add_middleware(RequestLoggingMiddleware)

app.include_router(health_router)
app.include_router(gateway_router)

