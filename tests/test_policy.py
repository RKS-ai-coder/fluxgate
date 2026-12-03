
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.core.policy import RateLimitPolicy, get_policy


def test_valid_policy():
    policy = RateLimitPolicy(
        client_id="client_123",
        requests_limit=50,
        window_seconds=120,
    )

    assert policy.client_id == "client_123"
    assert policy.requests_limit == 50
    assert policy.window_seconds == 120


def test_invalid_request_limit():
    with pytest.raises(ValidationError):
        RateLimitPolicy(
            client_id="client_123",
            requests_limit=0,
            window_seconds=60,
        )


def test_invalid_window():
    with pytest.raises(ValidationError):
        RateLimitPolicy(
            client_id="client_123",
            requests_limit=5,
            window_seconds=0,
        )


def test_empty_client_id():
    with pytest.raises(ValidationError):
        RateLimitPolicy(
            client_id="",
            requests_limit=5,
            window_seconds=60,
        )


def test_client_123_policy():
    policy = get_policy("client_123")

    assert policy.requests_limit == 5
    assert policy.window_seconds == 60


def test_client_456_policy():
    policy = get_policy("client_456")

    assert policy.requests_limit == 100
    assert policy.window_seconds == 60


def test_unknown_client_policy():
    with pytest.raises(HTTPException) as exc:
        get_policy("unknown_client")

    assert exc.value.status_code == 403
