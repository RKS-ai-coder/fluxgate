import asyncio
import os
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
import pytest_asyncio
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.rate_limiter import RedisRateLimiter


@pytest_asyncio.fixture
async def limiter():
    redis_url = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    redis_password = os.getenv("REDIS_PASSWORD")
    kwargs = {}
    if redis_password and urlsplit(redis_url).password is None:
        kwargs["password"] = redis_password
    redis = Redis.from_url(redis_url, **kwargs)
    await redis.ping()

    rate_limiter = RedisRateLimiter(redis)
    await rate_limiter.initialize()

    client_id = f"test_{uuid4().hex}"
    extra_keys: list[str] = []

    yield rate_limiter, redis, client_id, extra_keys

    await redis.delete(f"rate_limit:{client_id}", *extra_keys)
    await redis.aclose()


@pytest.mark.asyncio
async def test_allows_requests_until_limit_then_rejects(limiter):
    rate_limiter, _, client_id, _ = limiter

    first = await rate_limiter.check(client_id, 2, 60)
    second = await rate_limiter.check(client_id, 2, 60)
    third = await rate_limiter.check(client_id, 2, 60)

    assert first.allowed is True
    assert second.allowed is True
    assert second.current_requests == 2

    assert third.allowed is False
    assert third.current_requests == 2
    assert third.retry_after_ms > 0


@pytest.mark.asyncio
async def test_clients_have_independent_rate_limits(limiter):
    rate_limiter, _, client_id, extra_keys = limiter

    other_client_id = f"{client_id}_another"
    extra_keys.append(f"rate_limit:{other_client_id}")

    first = await rate_limiter.check(client_id, 1, 60)
    second = await rate_limiter.check(client_id, 1, 60)

    another_client = await rate_limiter.check(
        other_client_id,
        1,
        60,
    )

    assert first.allowed is True
    assert second.allowed is False
    assert another_client.allowed is True


@pytest.mark.asyncio
async def test_window_expiration_allows_new_request(limiter):
    rate_limiter, _, client_id, _ = limiter

    first = await rate_limiter.check(client_id, 1, 2)
    second = await rate_limiter.check(client_id, 1, 2)

    assert first.allowed is True
    assert second.allowed is False

    await asyncio.sleep(2.2)

    third = await rate_limiter.check(client_id, 1, 1)

    assert third.allowed is True
    assert third.current_requests == 1


@pytest.mark.asyncio
async def test_concurrent_requests_respect_limit(limiter):
    rate_limiter, _, client_id, _ = limiter

    results = await asyncio.gather(
        *[
            rate_limiter.check(client_id, 10, 60)
            for _ in range(100)
        ]
    )

    allowed = sum(result.allowed for result in results)
    rejected = sum(not result.allowed for result in results)

    assert allowed == 10
    assert rejected == 90


@pytest.mark.asyncio
async def test_redis_failure_does_not_allow_request():
    from unittest.mock import AsyncMock

    redis = AsyncMock(spec=Redis)
    limiter = RedisRateLimiter(redis)

    limiter._script = AsyncMock(
        side_effect=RedisError("Redis unavailable")
    )

    with pytest.raises(RedisError, match="Redis unavailable"):
        await limiter.check(
            client_id="failure_test_client",
            limit=10,
            window_seconds=60,
        )
