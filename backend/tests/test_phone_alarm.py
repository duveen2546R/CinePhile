"""Phone alarms through ntfy: set up, test, and an urgent alarm with every ticket alert email."""

import pytest
from fastapi.testclient import TestClient

from app.main import app

USER = {"name": "Asha Rao", "email": "asha@example.com", "password": "popcorn-2026"}


@pytest.fixture
def rings(monkeypatch):
    """Every alarm 'sent' to ntfy, as (topic, Push); nothing leaves the machine."""
    sent = []

    async def publish(topic, push):
        sent.append((topic, push))
        return True
    monkeypatch.setattr("app.notify.push.publish", publish)
    monkeypatch.setattr("app.api.phone_alarm.publish", publish)
    return sent


def _premium(on: bool):
    from sqlmodel import Session, select
    from app import db
    from app.models import User
    with Session(db.engine) as s:
        u = s.exec(select(User).where(User.email == USER["email"])).one()
        u.premium = on
        s.add(u)
        s.commit()


@pytest.fixture
def client(fake, sender):
    with TestClient(app) as c:
        assert c.post("/api/auth/register", json=USER).status_code == 201
        _premium(True)
        sender.sent.clear()
        yield c


def test_set_up_test_switch_off_and_new_topic(client, rings):
    assert client.get("/api/phone-alarm").json()["set_up"] is False
    assert client.post("/api/phone-alarm/test").status_code == 409
    a = client.post("/api/phone-alarm").json()
    assert a["set_up"] and a["enabled"] and a["topic"].startswith("cinephile-") and len(a["topic"]) == 34
    assert a["link"] == "https://ntfy.sh/" + a["topic"]
    assert client.post("/api/phone-alarm").json()["topic"] == a["topic"]   # switching on again keeps it
    assert client.post("/api/phone-alarm/test").json() == {"sent": True}
    assert rings[0][0] == a["topic"] and rings[0][1].title == "Cinephile test alarm"
    assert client.post("/api/phone-alarm/off").json()["enabled"] is False
    fresh = client.post("/api/phone-alarm/new-topic").json()
    assert fresh["topic"] != a["topic"] and fresh["enabled"] is True


def _watch_until_opened(client):
    w = client.post("/api/watches", json={"source": "fake", "city_code": "MUMBAI", "city_name": "Mumbai",
                                          "movie_query": "Dune", "movie_id": "FAKE-DUNE3",
                                          "formats": ["IMAX"]}).json()
    client.post(f"/api/watches/{w['id']}/poll")
    client.post(f"/api/watches/{w['id']}/poll")


def test_tickets_opening_rings_the_phone_with_the_email(client, sender, rings):
    topic = client.post("/api/phone-alarm").json()["topic"]
    _watch_until_opened(client)
    assert len(sender.sent) == 1                                  # the email still goes out
    assert len(rings) == 1 and rings[0][0] == topic
    push = rings[0][1]
    assert push.title == "Tickets opened: Dune: Part Three" or push.title.startswith("Tickets opened:")
    assert "Demo IMAX Lower Parel" in push.message and push.url


def test_no_alarm_unless_set_up_and_switched_on(client, sender, rings):
    client.post("/api/phone-alarm")
    client.post("/api/phone-alarm/off")
    _watch_until_opened(client)
    assert len(sender.sent) == 1 and rings == []


def test_ntfy_message_is_urgent_with_a_book_button(monkeypatch):
    import asyncio
    import httpx
    from app.notify import push as push_mod

    seen = {}

    def handler(req):
        import json
        seen.update(json.loads(req.content))
        return httpx.Response(200, json={"id": "x"})

    real = httpx.AsyncClient
    monkeypatch.setattr(push_mod.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    ok = asyncio.run(push_mod.publish("cinephile-abc", push_mod.Push("Tickets opened: Dune", "PVR · Fri",
                                                                     "https://example.com/book")))
    assert ok and seen["topic"] == "cinephile-abc" and seen["priority"] == 5
    assert seen["click"] == "https://example.com/book" and seen["actions"][0]["label"] == "Book now"


def test_topics_are_long_random_and_distinct():
    from app.notify.push import new_topic
    topics = {new_topic() for _ in range(500)}
    assert len(topics) == 500 and all(len(t) == 34 and t[10:].isalnum() and t.islower() for t in topics)


def test_phone_alarms_are_premium_only(client, sender, rings):
    client.post("/api/phone-alarm")                    # set up while premium
    _premium(False)
    a = client.get("/api/phone-alarm").json()
    assert a["premium"] is False and a["set_up"] is True
    for path in ("/api/phone-alarm", "/api/phone-alarm/test", "/api/phone-alarm/new-topic"):
        r = client.post(path)
        assert r.status_code == 403 and "premium" in r.json()["detail"]
    assert client.post("/api/phone-alarm/off").status_code == 200   # switching off is always allowed
    # Even an alarm left switched on stays silent once premium has ended.
    from sqlmodel import Session, select
    from app import db
    from app.models import PhoneAlarm
    with Session(db.engine) as s:
        row = s.exec(select(PhoneAlarm)).one()
        row.enabled = True
        s.add(row)
        s.commit()
    _watch_until_opened(client)                        # premium ended: email only, no alarm
    assert len(sender.sent) == 1 and rings == []


def test_tickets_already_open_when_the_watch_is_added_ring_too(client, sender, rings):
    client.post("/api/phone-alarm")
    # No format filter: Dune is bookable from the start, so the first check finds it open.
    w = client.post("/api/watches", json={"source": "fake", "city_code": "MUMBAI", "city_name": "Mumbai",
                                          "movie_query": "Dune", "movie_id": "FAKE-DUNE3"}).json()
    first = client.post(f"/api/watches/{w['id']}/poll").json()
    assert first["baseline"] and [e["kind"] for e in first["new_events"]] == ["booking_opened"]
    assert len(sender.sent) == 1 and len(rings) == 1   # "already open": the email and the alarm
    assert rings[0][1].title == "Tickets opened: Dune: Part Three"


def test_seat_release_rings_the_phone():
    from datetime import datetime
    from app.seats import seat_push
    w = {"movie_name": "Train", "venue_name": "PVR Palazzo", "screen": "AUDI 8",
         "show_datetime": datetime(2026, 12, 20, 20, 0).isoformat(), "booking_url": "https://example.com/seats"}
    rows = [{"area": "EL", "area_label": "ELITE", "row": "B", "free": 20, "total": 28}]
    p = seat_push({"watch": w, "rows": rows, "counts": []})
    assert p.title == "Row B released: Train" and "PVR Palazzo" in p.message and p.url.endswith("/seats")
    p = seat_push({"watch": w, "rows": [], "counts": [{"area_label": "ELITE", "gained": 12}]})
    assert p.title == "12 seats just opened: Train"
