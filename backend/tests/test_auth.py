from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import db
from app.main import app
from app.models import NotificationLog, User

ASHA = {"name": "Asha Rao", "email": "Asha@Example.com ", "password": "popcorn-2026"}
RAVI = {"name": "Ravi K", "email": "ravi@example.com", "password": "interval-2026"}
WATCH = {"source": "fake", "city_code": "MUMBAI", "movie_query": "Dune", "movie_id": "FAKE-DUNE3"}


def test_register_signs_in_and_sends_welcome_email(fake, sender):
    with TestClient(app) as c:
        r = c.post("/api/auth/register", json=ASHA)
        assert r.status_code == 201
        assert r.json()["email"] == "asha@example.com"
        cookie = r.headers["set-cookie"].lower()
        assert "cinephile_session=" in cookie and "httponly" in cookie and "samesite=lax" in cookie
        assert c.get("/api/auth/me").json()["name"] == "Asha Rao"

    assert len(sender.sent) == 1
    welcome = sender.sent[0]
    assert welcome.to == ["asha@example.com"]
    assert "Welcome" in welcome.subject and "Asha" in welcome.text
    with Session(db.engine) as s:
        user = s.exec(select(User)).one()
        assert user.password_hash.startswith("scrypt$") and "popcorn" not in user.password_hash
        log = s.exec(select(NotificationLog)).one()
        assert (log.kind, log.status, log.user_id) == ("welcome", "sent", user.id)


def test_register_validation_and_duplicates(fake, sender):
    with TestClient(app) as c:
        assert c.post("/api/auth/register", json={**ASHA, "password": "short"}).status_code == 422
        assert c.post("/api/auth/register", json={**ASHA, "email": "not-an-email"}).status_code == 422
        assert c.post("/api/auth/register", json=ASHA).status_code == 201
        dup = c.post("/api/auth/register", json={**ASHA, "email": "asha@example.com"})
        assert dup.status_code == 409


def test_login_logout_and_protected_routes(fake, sender):
    with TestClient(app) as c:
        c.post("/api/auth/register", json=ASHA)
        c.post("/api/auth/logout")
        assert c.get("/api/auth/me").status_code == 401
        assert c.get("/api/watches").status_code == 401
        assert c.get("/api/events/stream").status_code == 401

        bad = c.post("/api/auth/login", json={"email": "asha@example.com", "password": "nope-nope"})
        assert bad.status_code == 401
        unknown = c.post("/api/auth/login", json={"email": "who@example.com", "password": "x" * 9})
        assert unknown.status_code == 401 and unknown.json() == bad.json()

        ok = c.post("/api/auth/login", json={"email": " ASHA@example.com", "password": "popcorn-2026"})
        assert ok.status_code == 200
        assert c.get("/api/watches").status_code == 200


def test_too_many_wrong_passwords_is_slowed_down(fake, sender):
    with TestClient(app) as c:
        c.post("/api/auth/register", json=ASHA)
        codes = [c.post("/api/auth/login", json={"email": "asha@example.com", "password": "wrong-pass"})
                 .status_code for _ in range(9)]
        assert codes[:8] == [401] * 8 and codes[8] == 429
        # even the right password waits out the window
        right = c.post("/api/auth/login", json={"email": "asha@example.com", "password": "popcorn-2026"})
        assert right.status_code == 429


def test_users_only_see_their_own_watches_and_alerts(fake, sender):
    with TestClient(app) as asha, TestClient(app) as ravi:
        asha.post("/api/auth/register", json=ASHA)
        ravi.post("/api/auth/register", json=RAVI)
        w = asha.post("/api/watches", json={**WATCH, "formats": ["IMAX"]}).json()
        asha.post(f"/api/watches/{w['id']}/poll")
        asha.post(f"/api/watches/{w['id']}/poll")

        assert ravi.get("/api/watches").json() == []
        assert ravi.get("/api/events").json() == []
        assert ravi.get(f"/api/watches/{w['id']}").status_code == 404
        assert ravi.post(f"/api/watches/{w['id']}/poll").status_code == 404
        assert ravi.delete(f"/api/watches/{w['id']}").status_code == 404
        assert [e["kind"] for e in asha.get("/api/events").json()] == ["new_show", "booking_opened"]

        # Ravi watching the same movie gets his own alert, not blocked by Asha's.
        fake.release("FAKE-DUNE3", "IMAX 3D")
        w2 = ravi.post("/api/watches", json={**WATCH, "formats": ["IMAX 3D"]}).json()
        ravi.post(f"/api/watches/{w2['id']}/poll")
        fake.release("FAKE-DUNE3", "IMAX 3D")
        r = ravi.post(f"/api/watches/{w2['id']}/poll").json()
        assert [e["kind"] for e in r["new_events"]] == ["new_show"]

    alerts = [(m.to, m.subject.split(":")[0]) for m in sender.sent if "Welcome" not in m.subject]
    # Ravi's watch was added after an IMAX 3D show was already out: told at once, then the new show
    assert alerts == [(["asha@example.com"], "🎟️ Bookings open"),
                      (["ravi@example.com"], "🎟️ Already open"),
                      (["ravi@example.com"], "🎟️ Dune")]
