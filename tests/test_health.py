from redis.exceptions import RedisError


def test_health_check(client):
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "healthy"}


def test_readiness_check(client):
    response = client.get("/ready")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "dependencies": {"redis": "healthy"},
    }


def test_readiness_check_fails_when_redis_is_unavailable(
    client,
    monkeypatch,
):
    async def failing_ping():
        raise RedisError("Redis connection failed")

    monkeypatch.setattr(
        client.app.state.redis,
        "ping",
        failing_ping,
    )

    response = client.get("/ready")

    assert response.status_code == 503
    assert response.json()["detail"] == {
        "status": "not_ready",
        "dependencies": {"redis": "unavailable"},
    }
