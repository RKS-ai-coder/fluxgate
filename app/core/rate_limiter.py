from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from redis.asyncio import Redis

SCRIPT_PATH = (
    Path(__file__).parent / "scripts" / "sliding_window.lua"
)


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    current_requests: int
    retry_after_ms: int


class RedisRateLimiter:
    def __init__(self, redis: Redis):
        self.redis = redis
        self._script = None

    async def initialize(self) -> None:
        script = SCRIPT_PATH.read_text(encoding="utf-8")
        self._script = self.redis.register_script(script)

    async def check(
        self,
        client_id: str,
        limit: int,
        window_seconds: int,
    ) -> RateLimitResult:
        if self._script is None:
            raise RuntimeError("Rate limiter has not been initialized")

        request_id = str(uuid4())
        key = f"rate_limit:{client_id}"

        result = await self._script(
            keys=[key],
            args=[
                limit,
                window_seconds * 1000,
                request_id,
            ],
        )

        return RateLimitResult(
            allowed=bool(int(result[0])),
            current_requests=int(result[1]),
            retry_after_ms=int(result[2]),
        )
