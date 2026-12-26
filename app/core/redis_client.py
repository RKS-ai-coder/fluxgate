import math
import os
from urllib.parse import urlsplit

from redis.asyncio import Redis


def _parse_positive_float_env(name: str, default: float) -> float:
    raw = os.getenv(name)
    if not raw:
        return default

    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a positive number") from exc

    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a finite positive number")

    return value


def _parse_positive_int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if not raw:
        return default

    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a positive integer") from exc

    if value <= 0:
        raise ValueError(f"{name} must be a positive integer")

    return value


def _validate_redis_url(redis_url: str):
    parsed = urlsplit(redis_url)

    if parsed.scheme in {"redis", "rediss"}:
        if not parsed.hostname:
            raise ValueError("REDIS_URL must include a hostname")

        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("REDIS_URL has an invalid port") from exc

        if port is not None and not (1 <= port <= 65535):
            raise ValueError("REDIS_URL has an invalid port")

        if parsed.path not in {"", "/"} and not parsed.path.lstrip("/").isdigit():
            raise ValueError("REDIS_URL has an invalid database index")

        return parsed

    if parsed.scheme == "unix":
        if not parsed.path:
            raise ValueError("REDIS_URL must include a socket path")
        return parsed

    raise ValueError("REDIS_URL scheme must be redis, rediss, or unix")


def create_redis_client() -> Redis:
    redis_url = os.getenv(
        "REDIS_URL",
        "redis://localhost:6379/0",
    )
    parsed = _validate_redis_url(redis_url)

    socket_connect_timeout = _parse_positive_float_env(
        "REDIS_SOCKET_CONNECT_TIMEOUT",
        2.0,
    )
    socket_timeout = _parse_positive_float_env(
        "REDIS_SOCKET_TIMEOUT",
        2.0,
    )
    health_check_interval = _parse_positive_int_env(
        "REDIS_HEALTH_CHECK_INTERVAL",
        30,
    )

    kwargs: dict = {
        "decode_responses": False,
        "socket_connect_timeout": socket_connect_timeout,
        "socket_timeout": socket_timeout,
        "health_check_interval": health_check_interval,
    }

    redis_password = os.getenv("REDIS_PASSWORD")
    if redis_password:
        if parsed.password is not None or parsed.username is not None:
            raise ValueError(
                "Conflicting Redis credentials: provide credentials in either "
                "REDIS_URL or REDIS_PASSWORD, not both"
            )
        kwargs["password"] = redis_password

    return Redis.from_url(redis_url, **kwargs)