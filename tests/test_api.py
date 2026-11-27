"""FastAPI request/response integration checks."""

import json
import logging

from fastapi.testclient import TestClient

from app.api.routes import JsonLogFormatter, app, get_db


def test_json_log_timestamps_are_utc():
    record = logging.LogRecord("test", logging.INFO, "test.py", 1, "hello", (), None)
    record.created = 0
    formatted = json.loads(JsonLogFormatter().format(record))
    assert formatted["timestamp"] == "1970-01-01T00:00:00.000Z"


def test_job_endpoints_and_idempotency(session):
    def override_db():
        yield session

    app.dependency_overrides[get_db] = override_db
    try:
        client = TestClient(app)
        payload = {
            "team": "vision",
            "gpus": 1,
            "estimated_minutes": 15,
            "priority": "normal",
            "idempotency_key": "api-1",
        }
        created = client.post("/jobs", json=payload)
        assert created.status_code == 201
        repeated = client.post("/jobs", json=payload)
        assert repeated.status_code == 200
        assert repeated.json()["id"] == created.json()["id"]
        assert client.get(f"/jobs/{created.json()['id']}").status_code == 200
        assert client.get("/queue").json()[0]["status"] == "QUEUED"
        assert client.get("/health").json()["status"] == "ok"
        cancelled = client.post(f"/jobs/{created.json()['id']}/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "CANCELLED"
        invalid = client.post("/jobs", json={**payload, "gpus": 3})
        assert invalid.status_code == 422
        assert invalid.json()["error"] == "validation_error"
    finally:
        app.dependency_overrides.clear()
