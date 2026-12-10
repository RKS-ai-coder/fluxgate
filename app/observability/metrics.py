from prometheus_client import Counter, Gauge, Histogram

REQUEST_COUNT = Counter(
    "fluxgate_http_requests_total",
    "Total number of HTTP requests",
    ["method", "route", "status_code"],
)

REQUEST_DURATION = Histogram(
    "fluxgate_http_request_duration_seconds",
    "HTTP request duration in seconds",
    ["method", "route"],
)

REQUESTS_IN_PROGRESS = Gauge(
    "fluxgate_http_requests_in_progress",
    "Number of HTTP requests currently being processed",
)