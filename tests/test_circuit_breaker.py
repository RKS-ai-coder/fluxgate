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

    gen = await breaker.allow_request()
    for _ in range(3):
        await breaker.record_failure(gen)

    assert breaker.state == CircuitState.OPEN

    with pytest.raises(CircuitOpenError):
        await breaker.allow_request()


@pytest.mark.asyncio
async def test_success_closes_circuit():
    breaker = CircuitBreaker(
        failure_threshold=2,
        recovery_timeout=0.05,
    )

    gen = await breaker.allow_request()
    await breaker.record_failure(gen)
    await breaker.record_failure(gen)

    await asyncio.sleep(0.06)

    probe_gen = await breaker.allow_request()
    assert probe_gen > gen
    await breaker.record_success(probe_gen)

    assert breaker.state == CircuitState.CLOSED
    assert breaker.failure_count == 0
    assert breaker.generation > probe_gen


@pytest.mark.asyncio
async def test_failed_half_open_probe_reopens_circuit():
    breaker = CircuitBreaker(
        failure_threshold=2,
        recovery_timeout=0.05,
    )

    gen = await breaker.allow_request()
    await breaker.record_failure(gen)
    await breaker.record_failure(gen)

    await asyncio.sleep(0.06)

    probe_gen = await breaker.allow_request()
    assert breaker.state == CircuitState.HALF_OPEN

    await breaker.record_failure(probe_gen)

    assert breaker.state == CircuitState.OPEN
    assert breaker.generation > probe_gen


@pytest.mark.asyncio
async def test_only_one_half_open_probe_is_allowed():
    breaker = CircuitBreaker(
        failure_threshold=1,
        recovery_timeout=0.05,
    )

    gen = await breaker.allow_request()
    await breaker.record_failure(gen)
    await asyncio.sleep(0.06)

    probe_gen = await breaker.allow_request()

    with pytest.raises(CircuitOpenError):
        await breaker.allow_request()

    await breaker.record_success(probe_gen)
    assert breaker.state == CircuitState.CLOSED


@pytest.mark.asyncio
async def test_concurrent_requests_cannot_acquire_multiple_half_open_probes():
    breaker = CircuitBreaker(
        failure_threshold=1,
        recovery_timeout=0.05,
    )

    gen = await breaker.allow_request()
    await breaker.record_failure(gen)
    await asyncio.sleep(0.06)

    results = await asyncio.gather(
        *(breaker.allow_request() for _ in range(10)),
        return_exceptions=True,
    )

    admitted = [r for r in results if isinstance(r, int)]
    rejected = [r for r in results if isinstance(r, CircuitOpenError)]

    assert len(admitted) == 1
    assert len(rejected) == 9
    assert breaker.state == CircuitState.HALF_OPEN
    assert breaker.probe_in_progress is True

    await breaker.record_success(admitted[0])
    assert breaker.state == CircuitState.CLOSED


@pytest.mark.asyncio
async def test_upstreams_have_independent_circuits():
    registry = CircuitBreakerRegistry(
        failure_threshold=1,
        recovery_timeout=1,
    )

    billing = registry.get("http://billing")
    products = registry.get("http://products")

    billing_gen = await billing.allow_request()
    await billing.record_failure(billing_gen)

    assert billing.state == CircuitState.OPEN
    assert products.state == CircuitState.CLOSED

    products_gen = await products.allow_request()
    await products.record_success(products_gen)
    assert products.state == CircuitState.CLOSED


@pytest.mark.asyncio
async def test_release_probe_frees_half_open_without_changing_failures():
    breaker = CircuitBreaker(
        failure_threshold=1,
        recovery_timeout=0.05,
    )

    gen = await breaker.allow_request()
    await breaker.record_failure(gen)
    await asyncio.sleep(0.06)

    probe_gen = await breaker.allow_request()
    assert breaker.state == CircuitState.HALF_OPEN
    assert breaker.probe_in_progress is True
    assert breaker.failure_count == 1

    await breaker.release_probe(probe_gen)
    assert breaker.state == CircuitState.HALF_OPEN
    assert breaker.probe_in_progress is False
    assert breaker.failure_count == 1
    assert breaker.generation > probe_gen

    # Released probe token can no longer record outcomes against the breaker
    await breaker.record_success(probe_gen)
    assert breaker.state == CircuitState.HALF_OPEN

    # A new probe can now proceed with a newer generation and close the circuit
    next_probe_gen = await breaker.allow_request()
    assert next_probe_gen > probe_gen
    await breaker.record_success(next_probe_gen)
    assert breaker.state == CircuitState.CLOSED


@pytest.mark.asyncio
async def test_release_probe_is_noop_when_closed_or_open():
    breaker = CircuitBreaker(
        failure_threshold=1,
        recovery_timeout=10.0,
    )

    gen = await breaker.allow_request()
    await breaker.release_probe(gen)
    assert breaker.state == CircuitState.CLOSED
    assert breaker.probe_in_progress is False

    await breaker.record_failure(gen)
    assert breaker.state == CircuitState.OPEN
    open_gen = breaker.generation
    await breaker.release_probe(gen)
    await breaker.release_probe(open_gen)
    assert breaker.state == CircuitState.OPEN
    assert breaker.failure_count == 1
    assert breaker.generation == open_gen


@pytest.mark.asyncio
async def test_late_success_from_closed_generation_cannot_close_open_circuit():
    breaker = CircuitBreaker(
        failure_threshold=2,
        recovery_timeout=0.1,
    )

    # Request A is admitted while CLOSED under generation A.
    gen_a = await breaker.allow_request()
    other_gen = await breaker.allow_request()
    assert gen_a == other_gen

    # Other requests fail and open the circuit.
    await breaker.record_failure(other_gen)
    await breaker.record_failure(other_gen)
    assert breaker.state == CircuitState.OPEN
    opened_at = breaker.opened_at
    open_gen = breaker.generation
    assert open_gen > gen_a

    # Late success from generation A must be ignored.
    await breaker.record_success(gen_a)
    assert breaker.state == CircuitState.OPEN
    assert breaker.opened_at == opened_at
    assert breaker.failure_count == 2
    assert breaker.generation == open_gen

    # Requests remain rejected until recovery timeout expires.
    with pytest.raises(CircuitOpenError):
        await breaker.allow_request()

    await asyncio.sleep(0.11)

    # Recovery permits exactly one HALF_OPEN probe with a newer generation.
    probe_gen = await breaker.allow_request()
    assert probe_gen > open_gen
    assert breaker.state == CircuitState.HALF_OPEN
    with pytest.raises(CircuitOpenError):
        await breaker.allow_request()

    # Late success from generation A cannot close the HALF_OPEN circuit either.
    await breaker.record_success(gen_a)
    assert breaker.state == CircuitState.HALF_OPEN
    assert breaker.probe_in_progress is True

    # Real probe closes it.
    await breaker.record_success(probe_gen)
    assert breaker.state == CircuitState.CLOSED
    assert breaker.failure_count == 0


@pytest.mark.asyncio
async def test_stale_failure_cannot_reopen_or_mutate_newer_generation():
    breaker = CircuitBreaker(
        failure_threshold=1,
        recovery_timeout=0.05,
    )

    gen_a = await breaker.allow_request()
    await breaker.record_failure(gen_a)
    assert breaker.state == CircuitState.OPEN
    opened_at = breaker.opened_at

    # Stale failure during OPEN must not reset opened_at or increment failure_count.
    await breaker.record_failure(gen_a)
    assert breaker.state == CircuitState.OPEN
    assert breaker.opened_at == opened_at
    assert breaker.failure_count == 1

    await asyncio.sleep(0.06)

    probe_gen = await breaker.allow_request()
    assert breaker.state == CircuitState.HALF_OPEN

    # Stale failure during HALF_OPEN must not reopen or release the active probe.
    await breaker.record_failure(gen_a)
    assert breaker.state == CircuitState.HALF_OPEN
    assert breaker.probe_in_progress is True
    assert breaker.failure_count == 1

    # Complete recovery; stale failure during new CLOSED generation must be ignored.
    await breaker.record_success(probe_gen)
    assert breaker.state == CircuitState.CLOSED
    assert breaker.failure_count == 0

    await breaker.record_failure(gen_a)
    await breaker.record_failure(probe_gen)
    assert breaker.state == CircuitState.CLOSED
    assert breaker.failure_count == 0


@pytest.mark.asyncio
async def test_stale_release_probe_cannot_clear_newer_probe():
    breaker = CircuitBreaker(
        failure_threshold=1,
        recovery_timeout=0.05,
    )

    gen_a = await breaker.allow_request()
    await breaker.record_failure(gen_a)
    await asyncio.sleep(0.06)

    probe_1_gen = await breaker.allow_request()
    await breaker.record_failure(probe_1_gen)
    assert breaker.state == CircuitState.OPEN

    await asyncio.sleep(0.06)
    probe_2_gen = await breaker.allow_request()
    assert probe_2_gen > probe_1_gen
    assert breaker.state == CircuitState.HALF_OPEN
    assert breaker.probe_in_progress is True

    # Neither gen_a nor probe_1_gen may clear probe_2_gen.
    await breaker.release_probe(gen_a)
    await breaker.release_probe(probe_1_gen)
    assert breaker.probe_in_progress is True

    with pytest.raises(CircuitOpenError):
        await breaker.allow_request()

    # Matching generation releases probe_2_gen cleanly.
    await breaker.release_probe(probe_2_gen)
    assert breaker.probe_in_progress is False
