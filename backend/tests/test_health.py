"""/api/health says when the server started, so a host that slept (free Render) is visible."""

from fastapi.testclient import TestClient

from app.main import app


def test_health_reports_start_time_and_keepalive(fake):
    with TestClient(app) as c:
        h = c.get("/api/health").json()
    assert h["ok"] is True
    assert h["started_at"] and h["up_minutes"] >= 0
    assert "last_check_at" in h and "last_keepalive" in h and "keepalive_url" in h
