import pytest
from fastapi.testclient import TestClient
from redis import Redis as SyncRedis

from app.core.identity import create_api_key
from app.main import app


@pytest.fixture(autouse=True)
def reset_rate_limit_state():
    redis = SyncRedis.from_url("redis://localhost:6379/0")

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
