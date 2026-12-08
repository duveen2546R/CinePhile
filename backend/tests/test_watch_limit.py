"""Each account runs at most 2 watches at once, except the accounts listed as exempt."""

from fastapi.testclient import TestClient

from app.config import settings
from app.main import app

BODY = {"source": "fake", "city_code": "MUMBAI", "movie_query": "Dune"}


def _client(email):
    c = TestClient(app)
    c.__enter__()
    c.post("/api/auth/register", json={"name": "Asha", "email": email, "password": "popcorn-2026"})
    return c


def test_third_watch_is_refused_with_a_reason(fake, sender, monkeypatch):
    monkeypatch.setattr(settings, "watches_per_user", 2)
    c = _client("asha@example.com")
    try:
        assert c.get("/api/settings").json()["watch_limit"] == 2
        a = c.post("/api/watches", json=BODY).json()
        assert c.post("/api/watches", json={**BODY, "movie_query": "Train"}).status_code == 201
        r = c.post("/api/watches", json={**BODY, "movie_query": "Ramayana"})
        assert r.status_code == 409
        assert "up to 2 movies at a time" in r.json()["detail"] and "Stop or delete" in r.json()["detail"]
        # Editing a running watch is fine; stopping one frees a place.
        assert c.patch(f"/api/watches/{a['id']}", json={"language": "English"}).status_code == 200
        assert c.patch(f"/api/watches/{a['id']}", json={"active": False}).status_code == 200
        assert c.post("/api/watches", json={**BODY, "movie_query": "Ramayana"}).status_code == 201
        # ... and resuming the stopped one would make three again.
        r = c.patch(f"/api/watches/{a['id']}", json={"active": True})
        assert r.status_code == 409 and "up to 2" in r.json()["detail"]
    finally:
        c.__exit__(None, None, None)


def test_exempt_accounts_have_no_limit(fake, sender, monkeypatch):
    monkeypatch.setattr(settings, "watches_per_user", 2)
    monkeypatch.setattr(settings, "watch_limit_exempt_emails", "Owner@Example.com, other@example.com")
    c = _client("owner@example.com")
    try:
        assert c.get("/api/settings").json()["watch_limit"] is None
        for title in ("Dune", "Train", "Ramayana", "Coolie"):
            assert c.post("/api/watches", json={**BODY, "movie_query": title}).status_code == 201
    finally:
        c.__exit__(None, None, None)
