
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


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        # Accept only safe request IDs; generate one otherwise.
        request_id = request.headers.get("X-Request-ID")

        if not request_id or not REQUEST_ID_PATTERN.fullmatch(request_id):
            request_id = str(uuid4())

        request.state.request_id = request_id

        logger.info(
            "Request received",
            extra={"request_id": request_id},
        )

        # Exclude metrics scraping from application metrics.
        track_metrics = not request.url.path.startswith("/metrics")

        if track_metrics:
            REQUESTS_IN_PROGRESS.inc()

        start_time = time.perf_counter()

        try:
            response = await call_next(request)

        except Exception:
            logger.exception(
                "Request failed",
                extra={"request_id": request_id},
            )

            if track_metrics:
                route = request.scope.get("route")
                route_path = getattr(route, "path", "unmatched")

                REQUEST_COUNT.labels(
                    method=request.method,
                    route=route_path,
                    status_code="500",
                ).inc()

                REQUEST_DURATION.labels(
                    method=request.method,
                    route=route_path,
                ).observe(time.perf_counter() - start_time)

            raise

        finally:
            if track_metrics:
                REQUESTS_IN_PROGRESS.dec()

        response.headers["X-Request-ID"] = request_id

        if track_metrics:
            route = request.scope.get("route")
            route_path = getattr(route, "path", "unmatched")

            REQUEST_COUNT.labels(
                method=request.method,
                route=route_path,
                status_code=str(response.status_code),
            ).inc()

            REQUEST_DURATION.labels(
                method=request.method,
                route=route_path,
            ).observe(time.perf_counter() - start_time)

        logger.info(
            "Request completed",
            extra={"request_id": request_id},
        )

        return response
