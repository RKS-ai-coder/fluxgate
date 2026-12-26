import os
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from redis import Redis as SyncRedis

from app.core.identity import create_api_key
from app.main import app


def _sync_redis_from_env() -> SyncRedis:
    redis_url = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    redis_password = os.getenv("REDIS_PASSWORD")
    kwargs = {}
    if redis_password and urlsplit(redis_url).password is None:
        kwargs["password"] = redis_password
    return SyncRedis.from_url(redis_url, **kwargs)


@pytest.fixture(autouse=True)
def reset_rate_limit_state():
    redis = _sync_redis_from_env()

    redis.delete("rate_limit:client_123")
    redis.delete("rate_limit:client_456")

    yield

    redis.delete("rate_limit:client_123")
    redis.delete("rate_limit:client_456")
    redis.close()


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        api_key = create_api_key("client_123")
        test_client.headers["X-API-Key"] = api_key
        yield test_client
