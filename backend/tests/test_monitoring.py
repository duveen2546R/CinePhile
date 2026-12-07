"""Booking-only monitoring: stop confirmed watches and honor shared backoff."""

import asyncio
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.diff import bookings_confirmed
from app.main import app
from app.notify.bus import bus
from app.scheduler import Poller
from app.sources.base import BOOKABLE, ShowSnapshot, SourceError, WatchSpec


@pytest.fixture
def client(fake, sender):
    with TestClient(app) as client:
        client.post("/api/auth/register", json={
            "name": "Asha", "email": "asha@example.com", "password": "popcorn-2026",
        })
        sender.sent.clear()
        yield client


def create_watch(client, **extra):
    response = client.post("/api/watches", json={
        "source": "fake", "city_code": "MUMBAI", "movie_query": "Dune",
        "movie_id": "FAKE-DUNE3", **extra,
    })
    assert response.status_code == 201
    return response.json()


@pytest.mark.parametrize(("status", "filters", "expected"), [
    ("bookable", {"formats": ["IMAX"], "venue_ids": ["V1"], "language": "English"}, True),
    ("dates_open", {}, True),
    ("dates_open", {"venue_ids": ["V1"]}, False),
    ("dates_open", {"language": "English"}, False),
    ("open_at_theatre", {"venue_ids": ["V1"]}, True),
    ("open_at_theatre", {"venue_ids": ["V1"], "formats": ["IMAX"]}, False),
    ("open_at_theatre", {"venue_ids": ["V1"], "language": "English"}, False),
    ("likely_at_theatre", {"venue_ids": ["V1"]}, False),
    ("coming_soon", {}, False),
    ("not_open_yet", {}, False),
])
def test_only_confirmed_matching_bookings_finish_the_watch(status, filters, expected):
    assert bookings_confirmed(WatchSpec(city_code="X", movie_query="Movie", **filters), status) is expected


async def test_confirmed_watch_removes_job_and_stops_fetching(client, fake, sender):
    watch = create_watch(client)
    owner = client.get("/api/auth/me").json()["id"]
    messages = bus.subscribe(owner)
    poller = Poller()
    poller.scheduler.start()
    try:
        poller.sync_jobs()
        assert poller.job_for(watch["id"]) is not None
        result = await poller.poll_watch(watch["id"])
        assert result.ok and result.baseline
        assert poller.job_for(watch["id"]) is None
        assert fake.polls["FAKE-DUNE3"] == 1
        finished = client.get(f"/api/watches/{watch['id']}").json()
        assert finished["completed"] and not finished["active"]
        assert finished["last_movie_status"] == "bookable" and finished["next_poll_at"] is None
        again = await poller.poll_watch(watch["id"])
        assert again.skipped == "watch paused"
        assert fake.polls["FAKE-DUNE3"] == 1 and len(sender.sent) == 1
        updates = []
        while not messages.empty():
            updates.append(messages.get_nowait())
        watch_update = next(m for m in updates if m["type"] == "watch")
        assert watch_update["data"]["completed"] and not watch_update["data"]["active"]
    finally:
        bus.unsubscribe(messages)
        poller.shutdown()


async def test_filtered_watch_keeps_checking_until_matching_show_opens(client, fake):
    watch = create_watch(client, formats=["IMAX"], venue_ids=["DEMO-IMAX-LP"], language="English")
    poller = Poller()
    first = await poller.poll_watch(watch["id"])
    assert first.ok and first.show_count == 0
    pending = client.get(f"/api/watches/{watch['id']}").json()
    assert pending["active"] and not pending["completed"]
    second = await poller.poll_watch(watch["id"])
    assert second.ok and second.show_count == 1
    assert [e.kind for e in second.new_events] == ["booking_opened", "new_show"]
    finished = client.get(f"/api/watches/{watch['id']}").json()
    assert finished["completed"] and not finished["active"]
    assert (await poller.poll_watch(watch["id"])).skipped == "watch paused"
    assert fake.polls["FAKE-DUNE3"] == 2


def test_changing_filters_restarts_a_finished_watch(client):
    watch = create_watch(client)
    client.post(f"/api/watches/{watch['id']}/poll")
    changed = client.patch(f"/api/watches/{watch['id']}", json={"formats": ["4DX"]}).json()
    assert changed["active"] and not changed["completed"]
    assert changed["last_movie_status"] is None and changed["last_polled_at"] is None
    paused = client.patch(f"/api/watches/{watch['id']}", json={"formats": ["IMAX"], "active": False}).json()
    assert not paused["active"] and not paused["completed"]


async def test_queued_watches_respect_new_source_backoff(client, fake, monkeypatch):
    first_watch, second_watch = create_watch(client), create_watch(client)
    entered, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def refused(spec):
        nonlocal calls
        calls += 1
        entered.set()
        await release.wait()
        raise SourceError("HTTP 429", status_code=429, blocked=True)

    monkeypatch.setattr(fake, "fetch_shows", refused)
    poller = Poller()
    first = asyncio.create_task(poller.poll_watch(first_watch["id"]))
    await entered.wait()
    second = asyncio.create_task(poller.poll_watch(second_watch["id"]))
    await asyncio.sleep(0)  # allow the second check to queue behind the source lock
    release.set()
    one, two = await asyncio.gather(first, second)
    assert not one.ok and two.skipped == "source is backing off"
    assert calls == 1


async def test_filter_edit_during_fetch_cannot_finish_with_stale_results(client, fake, monkeypatch):
    watch = create_watch(client)
    entered, release = asyncio.Event(), asyncio.Event()
    fetch = fake.fetch_shows

    async def delayed(spec):
        entered.set()
        await release.wait()
        return await fetch(spec)

    monkeypatch.setattr(fake, "fetch_shows", delayed)
    poller = Poller()
    pending = asyncio.create_task(poller.poll_watch(watch["id"]))
    await entered.wait()
    changed = client.patch(f"/api/watches/{watch['id']}", json={"formats": ["4DX"]}).json()
    assert changed["active"]
    release.set()
    assert (await pending).skipped == "watch filters changed"
    latest = client.get(f"/api/watches/{watch['id']}").json()
    assert latest["active"] and not latest["completed"]
    assert latest["last_movie_status"] is None and latest["latest_shows"] == []


def test_fast_interval_is_reported_and_validated(client):
    assert settings.poll_seconds == 15 and settings.poll_min_seconds == 15
    watch = create_watch(client, poll_seconds=15)
    assert watch["interval_seconds"] == 15
    response = client.post("/api/watches", json={
        "source": "fake", "city_code": "MUMBAI", "movie_query": "Dune", "poll_seconds": 1,
    })
    assert response.status_code == 422


async def test_unidentified_activity_waits_then_alerts_despite_legacy_notice(client, fake, sender, monkeypatch):
    from sqlmodel import Session
    from app import db
    from app.models import ShowEvent

    day = date(2026, 12, 20)
    watch = create_watch(client, venue_ids=['V1'], date_from=str(day), date_to=str(day))
    owner = client.get('/api/auth/me').json()['id']
    confirmed = False

    async def fetch(spec):
        return ShowSnapshot(BOOKABLE, 'FAKE-DUNE3', 'Dune', shows=[], open_dates=[day],
                            venue_open_dates={'V1': [day]} if confirmed else {},
                            venue_likely_dates={'V1': [day]})

    monkeypatch.setattr(fake, 'fetch_shows', fetch)
    poller = Poller()
    result = await poller.poll_watch(watch['id'])
    assert result.ok and not result.new_events and not sender.sent
    pending = client.get(f"/api/watches/{watch['id']}").json()
    assert pending['active'] and not pending['completed']
    assert pending['last_movie_status'] == 'likely_at_theatre'
    # Simulate an earlier version having already sent the tentative notice.
    with Session(db.engine) as s:
        s.add(ShowEvent(user_id=owner, watch_id=watch['id'], kind='booking_opened', source='fake',
                        city_code='MUMBAI', movie_id='FAKE-DUNE3', movie_name='Dune', confidence='likely',
                        dedupe_key=f"u{owner}|fake|booking_opened|MUMBAI|FAKE-DUNE3|{day}|w{watch['id']}"))
        s.commit()
    confirmed = True
    result = await poller.poll_watch(watch['id'])
    assert [(e.kind, e.confidence) for e in result.new_events] == [('booking_opened', 'confirmed')]
    assert len(sender.sent) == 1
    finished = client.get(f"/api/watches/{watch['id']}").json()
    assert finished['completed'] and not finished['active']


async def test_each_check_stores_the_screens_it_saw(client, fake, monkeypatch):
    from sqlmodel import Session
    from app import db
    from app.theatres import known_screens

    day = date(2026, 12, 20)
    watch = create_watch(client, venue_ids=['V1'], date_from=str(day), date_to=str(day))
    seen = [[{'name': 'AUDI 5', 'formats': ['IMAX 2D']}], [{'name': 'AUDI 5', 'formats': ['IMAX 3D']},
                                                          {'name': 'AUDI 1', 'formats': ['2D']}]]

    async def fetch(spec):
        return ShowSnapshot(BOOKABLE, 'FAKE-DUNE3', 'Dune', shows=[], open_dates=[],
                            venue_screens={'V1': ('Demo Hall', seen.pop(0))})

    monkeypatch.setattr(fake, 'fetch_shows', fetch)
    poller = Poller()
    assert (await poller.poll_watch(watch['id'])).ok
    assert (await poller.poll_watch(watch['id'])).ok
    with Session(db.engine) as s:
        got = known_screens(s, 'fake', ['V1'])
    assert [(x['name'], x['formats']) for x in got] == [('AUDI 1', ['2D']), ('AUDI 5', ['IMAX 2D', 'IMAX 3D'])]


def test_watches_stop_the_day_after_their_date(client, fake):
    from datetime import timedelta
    from app.timeutil import now_ist

    today = now_ist().date()
    past = create_watch(client, date_from=str(today - timedelta(days=1)), date_to=str(today - timedelta(days=1)))
    current = create_watch(client, date_from=str(today), date_to=str(today))
    undated = create_watch(client)
    assert Poller().expire_watches() == 1
    by_id = {w["id"]: w for w in client.get("/api/watches").json()}
    assert not by_id[past["id"]]["active"] and by_id[past["id"]]["expired"] and not by_id[past["id"]]["completed"]
    assert by_id[current["id"]]["active"] and not by_id[current["id"]]["expired"]   # today still counts
    assert by_id[undated["id"]]["active"] and not by_id[undated["id"]]["expired"]   # no date: never expires
    # Resuming a passed date is refused; choosing a later date works.
    r = client.patch(f"/api/watches/{past['id']}", json={"active": True})
    assert r.status_code == 422 and "passed" in r.json()["detail"]
    later = str(today + timedelta(days=3))
    again = client.patch(f"/api/watches/{past['id']}", json={"date_from": later, "date_to": later})
    assert again.status_code == 200 and again.json()["active"] and not again.json()["expired"]
