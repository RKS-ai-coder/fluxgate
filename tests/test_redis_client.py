from unittest.mock import patch

import pytest

from app.core.redis_client import create_redis_client


def test_create_redis_client_applies_default_timeouts(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("REDIS_PASSWORD", raising=False)
    monkeypatch.delenv("REDIS_SOCKET_CONNECT_TIMEOUT", raising=False)
    monkeypatch.delenv("REDIS_SOCKET_TIMEOUT", raising=False)
    monkeypatch.delenv("REDIS_HEALTH_CHECK_INTERVAL", raising=False)

    with patch("app.core.redis_client.Redis.from_url") as mock_from_url:
        create_redis_client()

    mock_from_url.assert_called_once_with(
        "redis://localhost:6379/0",
        decode_responses=False,
        socket_connect_timeout=2.0,
        socket_timeout=2.0,
        health_check_interval=30,
    )


def test_create_redis_client_applies_env_timeouts_and_password(monkeypatch):
    monkeypatch.setenv("REDIS_URL", "redis://redis:6379/1")
    monkeypatch.setenv("REDIS_PASSWORD", "super-secret-test-value")
    monkeypatch.setenv("REDIS_SOCKET_CONNECT_TIMEOUT", "1.5")
    monkeypatch.setenv("REDIS_SOCKET_TIMEOUT", "3.0")
    monkeypatch.setenv("REDIS_HEALTH_CHECK_INTERVAL", "15")

    with patch("app.core.redis_client.Redis.from_url") as mock_from_url:
        create_redis_client()

    mock_from_url.assert_called_once_with(
        "redis://redis:6379/1",
        decode_responses=False,
        socket_connect_timeout=1.5,
        socket_timeout=3.0,
        health_check_interval=15,
        password="super-secret-test-value",
    )


def test_create_redis_client_rejects_conflicting_credentials_in_url_and_env(monkeypatch):
    monkeypatch.setenv("REDIS_PASSWORD", "env-pass")

    for url in (
        "redis://:url-pass@redis:6379/0",
        "redis://user:url-pass@redis:6379/0",
        "redis://:@redis:6379/0",
        "redis://user@redis:6379/0",
    ):
        monkeypatch.setenv("REDIS_URL", url)
        with pytest.raises(ValueError, match="Conflicting Redis credentials") as exc_info:
            create_redis_client()
        assert "env-pass" not in str(exc_info.value)
        assert "url-pass" not in str(exc_info.value)


def test_create_redis_client_accepts_credentials_in_url_only(monkeypatch):
    monkeypatch.delenv("REDIS_PASSWORD", raising=False)
    monkeypatch.setenv("REDIS_URL", "rediss://user:url-pass@redis.example:6380/2")

    with patch("app.core.redis_client.Redis.from_url") as mock_from_url:
        create_redis_client()

    assert "password" not in mock_from_url.call_args.kwargs
    assert mock_from_url.call_args.args[0] == "rediss://user:url-pass@redis.example:6380/2"


def test_create_redis_client_accepts_unix_socket_url(monkeypatch):
    monkeypatch.delenv("REDIS_PASSWORD", raising=False)
    monkeypatch.setenv("REDIS_URL", "unix:///var/run/redis/redis.sock")

    with patch("app.core.redis_client.Redis.from_url") as mock_from_url:
        create_redis_client()

    assert mock_from_url.call_args.args[0] == "unix:///var/run/redis/redis.sock"


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://localhost:6379/0",
        "localhost:6379",
        "redis:///0",
        "redis://localhost:abc/0",
        "redis://localhost:0/0",
        "redis://localhost:70000/0",
        "redis://localhost:6379/not-a-db",
        "unix://",
    ],
)
def test_create_redis_client_rejects_invalid_redis_url(monkeypatch, bad_url):
    monkeypatch.delenv("REDIS_PASSWORD", raising=False)
    monkeypatch.setenv("REDIS_URL", bad_url)

    with pytest.raises(ValueError, match="REDIS_URL"):
        create_redis_client()


@pytest.mark.parametrize(
    ("env_name", "bad_value"),
    [
        ("REDIS_SOCKET_CONNECT_TIMEOUT", "0"),
        ("REDIS_SOCKET_CONNECT_TIMEOUT", "-1"),
        ("REDIS_SOCKET_CONNECT_TIMEOUT", "nan"),
        ("REDIS_SOCKET_CONNECT_TIMEOUT", "inf"),
        ("REDIS_SOCKET_CONNECT_TIMEOUT", "abc"),
        ("REDIS_SOCKET_TIMEOUT", "0"),
        ("REDIS_SOCKET_TIMEOUT", "-2.5"),
        ("REDIS_HEALTH_CHECK_INTERVAL", "0"),
        ("REDIS_HEALTH_CHECK_INTERVAL", "-5"),
        ("REDIS_HEALTH_CHECK_INTERVAL", "1.5"),
    ],
)
def test_create_redis_client_rejects_invalid_timeout_env(
    monkeypatch,
    env_name,
    bad_value,
):
    monkeypatch.setenv(env_name, bad_value)

    with pytest.raises(ValueError, match=env_name):
        create_redis_client()
