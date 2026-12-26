import json
import logging

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.observability.logging import JSONFormatter, configure_logging


def test_health_request_is_recorded_in_metrics(client):
    response = client.get("/health")

    assert response.status_code == 200

    metrics_response = client.get("/metrics/")

    assert metrics_response.status_code == 200

    metrics = metrics_response.text

    assert 'fluxgate_http_requests_total{method="GET",route="/health",status_code="200"}' in metrics
    assert 'fluxgate_http_request_duration_seconds_count{method="GET",route="/health"}' in metrics


def test_metrics_endpoint_is_not_counted_as_application_traffic(client):
    client.get("/health")

    metrics_response = client.get("/metrics/")

    assert metrics_response.status_code == 200

    metrics = metrics_response.text

    assert "fluxgate_http_requests_in_progress 0.0" in metrics


def test_request_id_is_returned(client):
    response = client.get("/health")

    assert "x-request-id" in response.headers
    assert response.headers["x-request-id"]


def test_docs_and_metrics_enabled_by_default(client):
    assert client.get("/docs").status_code == 200
    assert client.get("/redoc").status_code == 200
    assert client.get("/openapi.json").status_code == 200
    assert client.get("/metrics/").status_code == 200


def test_docs_and_metrics_disabled_via_env(monkeypatch):
    monkeypatch.setenv("FLUXGATE_ENABLE_DOCS", "false")
    monkeypatch.setenv("FLUXGATE_ENABLE_METRICS", "false")

    disabled_app = create_app()
    with TestClient(disabled_app) as test_client:
        assert test_client.get("/docs").status_code == 404
        assert test_client.get("/redoc").status_code == 404
        assert test_client.get("/openapi.json").status_code == 404
        assert test_client.get("/metrics/").status_code == 404
        assert test_client.get("/metrics").status_code == 404
        assert test_client.get("/health").status_code == 200


@pytest.mark.parametrize(
    "env_name",
    ["FLUXGATE_ENABLE_DOCS", "FLUXGATE_ENABLE_METRICS"],
)
def test_invalid_boolean_feature_flag_rejected(monkeypatch, env_name):
    monkeypatch.setenv(env_name, "maybe")
    with pytest.raises(ValueError, match=env_name):
        create_app()


def test_security_headers_applied_to_health_and_errors(client):
    health = client.get("/health")
    assert health.headers["x-content-type-options"] == "nosniff"
    assert health.headers["x-frame-options"] == "DENY"
    assert "cache-control" not in health.headers

    unauth = TestClient(client.app).get("/api/products/items")
    assert unauth.status_code == 401
    assert unauth.headers["x-content-type-options"] == "nosniff"
    assert unauth.headers["x-frame-options"] == "DENY"
    assert unauth.headers["cache-control"] == "no-store"


def test_configure_logging_suppresses_httpx_and_httpcore_info():
    configure_logging()
    assert logging.getLogger("httpx").level >= logging.WARNING
    assert logging.getLogger("httpcore").level >= logging.WARNING


def test_json_formatter_emits_allowlisted_fields_only():
    formatter = JSONFormatter()
    record = logging.LogRecord(
        name="fluxgate.requests",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Request completed",
        args=(),
        exc_info=None,
    )
    record.request_id = "req-1"
    record.method = "GET"
    record.route = "/api/{path:path}"
    record.status_code = 200
    record.duration_ms = 12.34
    record.query_string = "token=should-not-appear"

    payload = json.loads(formatter.format(record))
    assert payload["request_id"] == "req-1"
    assert payload["method"] == "GET"
    assert payload["route"] == "/api/{path:path}"
    assert payload["status_code"] == 200
    assert payload["duration_ms"] == 12.34
    assert "query_string" not in payload
    assert "should-not-appear" not in json.dumps(payload)


def test_request_logs_omit_query_string_secrets(client, caplog):
    with caplog.at_level(logging.INFO, logger="fluxgate.requests"):
        response = client.get("/health?secret_token=super-secret-query-value")

    assert response.status_code == 200
    assert "super-secret-query-value" not in caplog.text
    completed = [r for r in caplog.records if r.getMessage() == "Request completed"]
    assert completed
    assert completed[-1].method == "GET"
    assert completed[-1].route == "/health"
    assert completed[-1].status_code == 200
    assert isinstance(completed[-1].duration_ms, float)
