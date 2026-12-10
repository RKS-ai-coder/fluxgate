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
