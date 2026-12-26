
import asyncio

import pytest

from app.core.circuit_breaker import (
    CircuitBreaker,
    CircuitBreakerRegistry,
    CircuitOpenError,
    CircuitState,
)


@pytest.mark.asyncio
async def test_circuit_opens_after_failure_threshold():
    breaker = CircuitBreaker(
        failure_threshold=3,
        recovery_timeout=1,
    )

    for _ in range(3):
        await breaker.record_failure()

    assert breaker.state == CircuitState.OPEN

    with pytest.raises(CircuitOpenError):
        await breaker.allow_request()


@pytest.mark.asyncio
async def test_success_closes_circuit():
    breaker = CircuitBreaker(
        failure_threshold=2,
        recovery_timeout=0.05,
    )

    await breaker.record_failure()
    await breaker.record_failure()

    await asyncio.sleep(0.6)

    await breaker.allow_request()
    await breaker.record_success()

    assert breaker.state == CircuitState.CLOSED
    assert breaker.failure_count == 0


@pytest.mark.asyncio
async def test_failed_half_open_probe_reopens_circuit():
    breaker = CircuitBreaker(
        failure_threshold=2,
        recovery_timeout=0.05,
    )

    await breaker.record_failure()
    await breaker.record_failure()

    await asyncio.sleep(0.06)

    await breaker.allow_request()
    assert breaker.state == CircuitState.HALF_OPEN

    await breaker.record_failure()

    assert breaker.state == CircuitState.OPEN


@pytest.mark.asyncio
async def test_only_one_half_open_probe_is_allowed():
    breaker = CircuitBreaker(
        failure_threshold=1,
        recovery_timeout=0.05,
    )

    await breaker.record_failure()
    await asyncio.sleep(0.06)

    await breaker.allow_request()

    with pytest.raises(CircuitOpenError):
        await breaker.allow_request()

    await breaker.record_success()


@pytest.mark.asyncio
async def test_upstreams_have_independent_circuits():
    registry = CircuitBreakerRegistry(
        failure_threshold=1,
        recovery_timeout=1,
    )

    billing = registry.get("http://billing")
    products = registry.get("http://products")

    await billing.record_failure()

    assert billing.state == CircuitState.OPEN
    assert products.state == CircuitState.CLOSED

    await products.allow_request()
    await products.record_success()


@pytest.mark.asyncio
async def test_release_probe_frees_half_open_without_changing_failures():
    breaker = CircuitBreaker(
        failure_threshold=1,
        recovery_timeout=0.05,
    )

    await breaker.record_failure()
    await asyncio.sleep(0.06)

    await breaker.allow_request()
    assert breaker.state == CircuitState.HALF_OPEN
    assert breaker.probe_in_progress is True
    assert breaker.failure_count == 1

    await breaker.release_probe()
    assert breaker.state == CircuitState.HALF_OPEN
    assert breaker.probe_in_progress is False
    assert breaker.failure_count == 1

    # Another probe can now proceed and close the circuit
    await breaker.allow_request()
    await breaker.record_success()
    assert breaker.state == CircuitState.CLOSED


@pytest.mark.asyncio
async def test_release_probe_is_noop_when_closed_or_open():
    breaker = CircuitBreaker(
        failure_threshold=1,
        recovery_timeout=10.0,
    )

    await breaker.release_probe()
    assert breaker.state == CircuitState.CLOSED
    assert breaker.probe_in_progress is False

    await breaker.record_failure()
    assert breaker.state == CircuitState.OPEN
    await breaker.release_probe()
    assert breaker.state == CircuitState.OPEN
    assert breaker.failure_count == 1
