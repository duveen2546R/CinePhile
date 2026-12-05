"""Whole pipeline with the demo source: API -> poll -> diff -> DB -> SSE bus -> email."""

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import db
from app.main import app
from app.models import NotificationLog, ShowEvent, SourceHealth
from app.notify.bus import bus
from app.sources.base import SourceError


USER = {"name": "Asha Rao", "email": "asha@example.com", "password": "popcorn-2026"}


@pytest.fixture
def client(fake, sender):
    with TestClient(app) as c:
        assert c.post("/api/auth/register", json=USER).status_code == 201
        sender.sent.clear()  # drop the welcome email; these tests count alert emails
        yield c


def drain(q):
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


def test_new_imax_show_gives_one_event_one_sse_one_email(client, fake, sender):
    me = client.get("/api/auth/me").json()["id"]
    q = bus.subscribe(me)
    other = bus.subscribe(me + 1000)  # someone else's browser
    w = client.post("/api/watches", json={
        "source": "fake", "city_code": "MUMBAI", "city_name": "Mumbai",
        "movie_query": "Dune", "movie_id": "FAKE-DUNE3", "formats": ["IMAX"],
    }).json()

    r1 = client.post(f"/api/watches/{w['id']}/poll").json()
    assert r1["ok"] and r1["baseline"] and r1["new_events"] == []

    r2 = client.post(f"/api/watches/{w['id']}/poll").json()
    # first IMAX show for this watch = bookings open for it, plus the show itself
    assert [e["kind"] for e in r2["new_events"]] == ["booking_opened", "new_show"]
    ev = r2["new_events"][1]
    assert (ev["kind"], ev["format"], ev["venue_name"]) == ("new_show", "IMAX 2D", "Demo IMAX Lower Parel")

    r3 = client.post(f"/api/watches/{w['id']}/poll").json()
    assert r3["new_events"] == []  # never alert twice

    sse = [m for m in drain(q) if m["type"] == "show_event"]
    leaked = drain(other)
    bus.unsubscribe(q)
    bus.unsubscribe(other)
    assert len(sse) == 2
    assert [m["type"] for m in leaked if m["type"] != "source_health"] == []
    assert len(sender.sent) == 1
    assert "IMAX 2D" in sender.sent[0].subject and "Demo IMAX Lower Parel" in sender.sent[0].html
    assert sender.sent[0].to == ["asha@example.com"]
    assert client.get("/api/events").json()[0]["format"] == "IMAX 2D"
    logs = client.get("/api/notifications").json()
    assert [(l["kind"], l["status"]) for l in logs] == [("digest", "sent"), ("welcome", "sent")]


def test_booking_opened_sends_single_digest(client, fake, sender):
    w = client.post("/api/watches", json={"source": "fake", "city_code": "MUMBAI",
                                          "movie_query": "Avengers", "movie_id": "FAKE-AVSW"}).json()
    assert client.post(f"/api/watches/{w['id']}/poll").json()["movie_status"] == "coming_soon"
    r = client.post(f"/api/watches/{w['id']}/poll").json()
    assert sorted(e["kind"] for e in r["new_events"]) == ["booking_opened", "new_show", "new_show"]
    assert len(sender.sent) == 1
    assert "Bookings are open" in sender.sent[0].html


def test_manual_release_and_filter_change_rebaselines(client, fake, sender):
    w = client.post("/api/watches", json={"source": "fake", "city_code": "MUMBAI",
                                          "movie_query": "Dune", "movie_id": "FAKE-DUNE3",
                                          "formats": ["4DX"]}).json()
    client.post(f"/api/watches/{w['id']}/poll")
    client.post("/api/sources/fake/release", params={"format": "4DX 3D"})
    r = client.post(f"/api/watches/{w['id']}/poll").json()
    assert [e["format"] for e in r["new_events"]] == [None, "4DX 3D"]  # booking_opened + show

    # Widening the filter must not report existing 2D/IMAX shows as new.
    client.patch(f"/api/watches/{w['id']}", json={"formats": []})
    assert client.post(f"/api/watches/{w['id']}/poll").json()["baseline"] is True
    assert client.post(f"/api/watches/{w['id']}/poll").json()["new_events"] == []


def test_blocked_source_backs_off_and_emails_once(client, fake, sender):
    w = client.post("/api/watches", json={"source": "fake", "city_code": "MUMBAI",
                                          "movie_query": "Dune", "movie_id": "FAKE-DUNE3"}).json()
    fake.fail_next = [SourceError("HTTP 429", status_code=429, blocked=True),
                      SourceError("HTTP 429", status_code=429, blocked=True)]
    assert client.post(f"/api/watches/{w['id']}/poll").json()["ok"] is False
    assert client.post(f"/api/watches/{w['id']}/poll").json()["ok"] is False  # forced retry

    with Session(db.engine) as s:
        h = s.get(SourceHealth, "fake")
        assert h.degraded and h.consecutive_failures == 2 and h.backoff_until is not None
        degraded = s.exec(select(NotificationLog).where(NotificationLog.kind == "degraded")).all()
    assert len(degraded) == 1
    assert len(sender.sent) == 1 and "not responding" in sender.sent[0].subject
    assert sender.sent[0].to == ["asha@example.com"]

    # A scheduled (non-forced) poll respects the backoff and does not call the source.
    import asyncio
    from app.scheduler import poller
    res = asyncio.run(poller.poll_watch(w["id"]))
    assert res.skipped and "backing off" in res.skipped

    # Recovery clears the health state.
    assert client.post(f"/api/watches/{w['id']}/poll").json()["ok"] is True
    with Session(db.engine) as s:
        h = s.get(SourceHealth, "fake")
        assert not h.degraded and h.consecutive_failures == 0


def test_email_not_configured_is_logged_as_skipped(fake):
    from app.notify import email as email_mod
    email_mod.set_sender(None)  # real Brevo sender with no key
    with TestClient(app) as c:
        c.post("/api/auth/register", json=USER)
        log = c.post("/api/notifications/test").json()
    assert log["status"] == "skipped" and "BREVO_API_KEY" in log["error"]
    with Session(db.engine) as s:
        assert s.exec(select(ShowEvent)).all() == []


async def test_brevo_ip_block_is_explained():
    import httpx
    from app.notify.email import BrevoEmailSender, EmailMessage

    body = '{"code":"unauthorized","message":"We have detected you are using an unrecognised IP address 192.0.2.1."}'
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(401, text=body)

    s = BrevoEmailSender("xkeysib-test", "from@example.com", "Cinephile",
                         client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    import pytest as _pt
    with _pt.raises(RuntimeError) as ei:
        await s.send(EmailMessage("s", "<p>h</p>", "t", ["to@example.com"]))
    assert "Authorized IPs" in str(ei.value)
    assert len(calls) == 1  # a 401 is not retried


def test_brevo_permission_error_is_explained():
    from app.notify.email import _explain_brevo_error
    body = '{"message":"api key is not authorized for resource \\"transactional.email\\"","code":"permission_denied"}'
    assert "Transactional emails' permission" in _explain_brevo_error(403, body)


async def test_keepalive_targets_the_public_url(monkeypatch):
    import httpx
    from app.config import settings
    from app.scheduler import poller

    monkeypatch.setattr(settings, "keepalive_url", "")
    monkeypatch.setattr(settings, "render_external_url", "https://cinephile.onrender.com/")
    assert settings.keepalive_target == "https://cinephile.onrender.com/api/health"
    monkeypatch.setattr(settings, "keepalive_url", "https://example.org/api/health")
    assert settings.keepalive_target == "https://example.org/api/health"
    monkeypatch.setattr(settings, "keepalive_url", "")
    monkeypatch.setattr(settings, "render_external_url", "")
    assert settings.keepalive_target == ""  # local dev: no pinging

    seen = []
    real = httpx.AsyncClient

    class Fake(real):
        def __init__(self, *a, **kw):
            kw["transport"] = httpx.MockTransport(lambda req: seen.append(str(req.url)) or httpx.Response(200))
            super().__init__(*a, **kw)

    monkeypatch.setattr(httpx, "AsyncClient", Fake)
    monkeypatch.setattr(settings, "render_external_url", "https://cinephile.onrender.com")
    assert await poller.keepalive() is True
    assert seen == ["https://cinephile.onrender.com/api/health"]
