
import logging
import re
import time
from uuid import uuid4

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from app.observability.metrics import (
    REQUEST_COUNT,
    REQUEST_DURATION,
    REQUESTS_IN_PROGRESS,
)

logger = logging.getLogger("fluxgate.requests")

REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")

_NO_STORE_STATUS_CODES = {401, 403, 429}


def _replace_header(response: Response, name: str, value: str) -> None:
    header_key = name.lower().encode("latin-1")
    response.raw_headers = [
        (raw_name, raw_value)
        for raw_name, raw_value in response.raw_headers
        if raw_name.lower() != header_key
    ]
    response.raw_headers.append((header_key, value.encode("latin-1")))


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        # Accept only safe request IDs; generate one otherwise.
        request_id = request.headers.get("X-Request-ID")

        if not request_id or not REQUEST_ID_PATTERN.fullmatch(request_id):
            request_id = str(uuid4())

        request.state.request_id = request_id

        logger.info(
            "Request received",
            extra={
                "request_id": request_id,
                "method": request.method,
            },
        )

        # Exclude metrics scraping from application metrics.
        track_metrics = not request.url.path.startswith("/metrics")

        if track_metrics:
            REQUESTS_IN_PROGRESS.inc()

        start_time = time.perf_counter()

        try:
            response = await call_next(request)

        except Exception:
            duration_s = time.perf_counter() - start_time
            route = request.scope.get("route")
            route_path = getattr(route, "path", "unmatched")

            logger.exception(
                "Request failed",
                extra={
                    "request_id": request_id,
                    "method": request.method,
                    "route": route_path,
                    "status_code": 500,
                    "duration_ms": round(duration_s * 1000, 2),
                },
            )

            if track_metrics:
                REQUEST_COUNT.labels(
                    method=request.method,
                    route=route_path,
                    status_code="500",
                ).inc()

                REQUEST_DURATION.labels(
                    method=request.method,
                    route=route_path,
                ).observe(duration_s)

            raise

        finally:
            if track_metrics:
                REQUESTS_IN_PROGRESS.dec()

        duration_s = time.perf_counter() - start_time
        route = request.scope.get("route")
        route_path = getattr(route, "path", "unmatched")

        _replace_header(response, "X-Request-ID", request_id)
        _replace_header(response, "X-Content-Type-Options", "nosniff")
        _replace_header(response, "X-Frame-Options", "DENY")

        if (
            response.status_code in _NO_STORE_STATUS_CODES
            or response.status_code >= 500
        ):
            _replace_header(response, "Cache-Control", "no-store")

        if track_metrics:
            REQUEST_COUNT.labels(
                method=request.method,
                route=route_path,
                status_code=str(response.status_code),
            ).inc()

            REQUEST_DURATION.labels(
                method=request.method,
                route=route_path,
            ).observe(duration_s)

        logger.info(
            "Request completed",
            extra={
                "request_id": request_id,
                "method": request.method,
                "route": route_path,
                "status_code": response.status_code,
                "duration_ms": round(duration_s * 1000, 2),
            },
        )

        return response
