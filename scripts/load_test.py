import argparse
import asyncio
import json
import os
import time
from collections import Counter

import httpx


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    index = min(len(sorted_values) - 1, max(0, round((pct / 100.0) * (len(sorted_values) - 1))))
    return sorted_values[index]


async def run_load_test(
    urls: list[str],
    path: str,
    total_requests: int,
    concurrency: int,
    api_key: str | None,
    warmup_requests: int = 0,
) -> dict:
    headers = {"X-API-Key": api_key} if api_key else {}
    latencies_ms: list[float] = []
    statuses: Counter[str] = Counter()
    errors = 0

    limits = httpx.Limits(
        max_connections=max(concurrency, 20),
        max_keepalive_connections=max(concurrency, 20),
    )

    async with httpx.AsyncClient(timeout=10.0, limits=limits) as client:
        async def send_request(index: int, record: bool) -> None:
            nonlocal errors
            url = urls[index % len(urls)].rstrip("/") + path
            start = time.perf_counter()
            try:
                response = await client.get(url, headers=headers)
                _ = response.content
                elapsed_ms = (time.perf_counter() - start) * 1000
                if record:
                    latencies_ms.append(elapsed_ms)
                    statuses[str(response.status_code)] += 1
            except httpx.HTTPError:
                elapsed_ms = (time.perf_counter() - start) * 1000
                if record:
                    latencies_ms.append(elapsed_ms)
                    errors += 1

        async def run_pool(count: int, record: bool) -> float:
            queue: asyncio.Queue[int] = asyncio.Queue()
            for idx in range(count):
                queue.put_nowait(idx)

            async def worker() -> None:
                while True:
                    try:
                        idx = queue.get_nowait()
                    except asyncio.QueueEmpty:
                        return
                    await send_request(idx, record=record)

            worker_count = max(1, min(concurrency, count))
            started = time.perf_counter()
            await asyncio.gather(*(worker() for _ in range(worker_count)))
            return time.perf_counter() - started

        if warmup_requests > 0:
            await run_pool(warmup_requests, record=False)

        duration_s = await run_pool(total_requests, record=True)

    latencies_ms.sort()
    return {
        "targets": urls,
        "path": path,
        "warmup_requests": warmup_requests,
        "total_requests": total_requests,
        "concurrency": concurrency,
        "duration_s": round(duration_s, 4),
        "rps": round(total_requests / duration_s, 2) if duration_s > 0 else 0.0,
        "statuses": dict(statuses),
        "errors": errors,
        "latency_ms": {
            "min": round(latencies_ms[0], 2) if latencies_ms else 0.0,
            "p50": round(_percentile(latencies_ms, 50), 2),
            "p95": round(_percentile(latencies_ms, 95), 2),
            "p99": round(_percentile(latencies_ms, 99), 2),
            "max": round(latencies_ms[-1], 2) if latencies_ms else 0.0,
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="FluxGate async load tester")
    parser.add_argument(
        "--urls",
        default="http://localhost:8080",
        help="Comma-separated gateway base URLs",
    )
    parser.add_argument("--path", default="/health")
    parser.add_argument("--requests", type=int, default=100)
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument(
        "--warmup",
        type=int,
        default=0,
        help="Unmeasured warm-up requests sent before timing begins",
    )
    parser.add_argument(
        "--api-key-env",
        default="",
        help="Name of environment variable holding X-API-Key",
    )
    args = parser.parse_args()

    api_key = os.getenv(args.api_key_env) if args.api_key_env else None
    urls = [u.strip() for u in args.urls.split(",") if u.strip()]

    result = asyncio.run(
        run_load_test(
            urls=urls,
            path=args.path,
            total_requests=args.requests,
            concurrency=args.concurrency,
            api_key=api_key,
            warmup_requests=args.warmup,
        )
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
