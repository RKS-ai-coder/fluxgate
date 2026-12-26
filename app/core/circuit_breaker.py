import asyncio
import time
from dataclasses import dataclass
from enum import Enum


class CircuitState(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitOpenError(Exception):
    pass


@dataclass
class CircuitBreaker:
    failure_threshold: int = 5
    recovery_timeout: float = 30.0

    def __post_init__(self):
        self.state = CircuitState.CLOSED
        self.failure_count = 0
        self.opened_at = None
        self.probe_in_progress = False
        self.lock = asyncio.Lock()

    async def allow_request(self) -> None:
        async with self.lock:
            if self.state == CircuitState.OPEN:
                elapsed = time.monotonic() - self.opened_at

                if elapsed < self.recovery_timeout:
                    raise CircuitOpenError("Circuit is open")

                self.state = CircuitState.HALF_OPEN

            if self.state == CircuitState.HALF_OPEN:
                if self.probe_in_progress:
                    raise CircuitOpenError(
                        "Circuit is waiting for recovery probe"
                    )

                self.probe_in_progress = True

    async def record_success(self) -> None:
        async with self.lock:
            self.failure_count = 0
            self.state = CircuitState.CLOSED
            self.opened_at = None
            self.probe_in_progress = False

    async def record_failure(self) -> None:
        async with self.lock:
            self.failure_count += 1
            self.probe_in_progress = False

            if (
                self.state == CircuitState.HALF_OPEN
                or self.failure_count >= self.failure_threshold
            ):
                self.state = CircuitState.OPEN
                self.opened_at = time.monotonic()

    async def release_probe(self) -> None:
        async with self.lock:
            if self.state == CircuitState.HALF_OPEN:
                self.probe_in_progress = False


class CircuitBreakerRegistry:
    def __init__(
        self,
        failure_threshold: int = 5,
        recovery_timeout: float = 30.0,
    ):
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self.breakers: dict[str, CircuitBreaker] = {}

    def get(self, upstream: str) -> CircuitBreaker:
        if upstream not in self.breakers:
            self.breakers[upstream] = CircuitBreaker(
                failure_threshold=self.failure_threshold,
                recovery_timeout=self.recovery_timeout,
            )

        return self.breakers[upstream]
