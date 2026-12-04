from fastapi import HTTPException
from pydantic import BaseModel, Field


class RateLimitPolicy(BaseModel):
    client_id: str = Field(min_length=1)
    requests_limit: int = Field(gt=0)
    window_seconds: int = Field(gt=0)


POLICIES = {
    "client_123": RateLimitPolicy(
        client_id="client_123",
        requests_limit=5,
        window_seconds=60,
    ),
    "client_456": RateLimitPolicy(
        client_id="client_456",
        requests_limit=100,
        window_seconds=60,
    ),
}


def get_policy(client_id: str) -> RateLimitPolicy:
    policy = POLICIES.get(client_id)

    if policy is None:
        raise HTTPException(
            status_code=403,
            detail="No rate-limit policy configured for this client",
        )

    return policy