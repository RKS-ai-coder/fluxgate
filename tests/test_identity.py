from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_valid_client_id():
    response = client.get(
        "/api/payments",
        headers={"X-Client-ID": "client_123"}
    )

    assert response.status_code == 200
    assert response.json()["client_id"] == "client_123"


def test_missing_client_id():
    response = client.get("/api/payments")

    assert response.status_code == 401


def test_empty_client_id():
    response = client.get(
        "/api/payments",
        headers={"X-Client-ID": ""}
    )

    assert response.status_code == 401