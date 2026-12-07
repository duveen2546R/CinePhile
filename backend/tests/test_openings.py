"""Openings feed: grouped cards, only bookable shows, and premium "just opened" at your theatres."""

import asyncio
import json as _json
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import db
from app.main import app
from app.models import TheatreOpening, User, Watch
from app.scheduler import Poller
from app.sources import set_adapters
from app.sources.district import DistrictAdapter
from app.timeutil import now_ist


def _session(sid, content, when, lang="Tamil", audi="AUDI 8", fmt="2D"):
    return {"sid": sid, "cid": 1022274, "pid": 1707, "mid": f"M{content}", "fid": "f", "contentId": content,
            "showTimeLocal": when.strftime("%Y-%m-%dT%H:%M:%S"), "scrnFmt": fmt, "lang": lang, "audi": audi,
            "avail": 40, "total": 100}


class Theatre:
    """PVR Palazzo's dated page, whose movies the test changes between checks."""

    def __init__(self, day):
        self.day = day
        self.sessions = []
        self.names = {168832: "Train", 176276: "Ramayana", 207332: "Dune: Part Three"}

    def page(self):
        state = {"1022274": {"meta": {"cinema": {"name": "PVR Palazzo"},
                                      "groupedMovies": [{"contentId": k, "name": v} for k, v in self.names.items()]},
                             "data": {"sessionDates": [self.day.isoformat()]},
                             "arrangedSessions": [{"sessions": self.sessions}]}}
        return ('<script id="__NEXT_DATA__" type="application/json">'
                + _json.dumps({"props": {"pageProps": {"data": {"serverState": state}}}}) + "</script>")


@pytest.fixture
def setup(sender):
    day = (now_ist() + timedelta(days=3)).date()
    at = lambda h: now_ist().replace(hour=h, minute=0, second=0, microsecond=0) + timedelta(days=3)  # noqa: E731
    t = Theatre(day)
    t.sessions = [_session("1", 168832, at(10)), _session("2", 168832, at(20), audi="AUDI 5", fmt="IMAX 2D")]
    d = DistrictAdapter(min_interval=0, client=httpx.AsyncClient(transport=httpx.MockTransport(
        lambda req: httpx.Response(200, text=t.page()) if req.url.path == "/movies/cinema-CD1022274" else httpx.Response(404))))
    set_adapters({"district": d})
    c = TestClient(app)
    c.__enter__()
    c.post("/api/auth/register", json={"name": "Asha", "email": "asha@example.com", "password": "popcorn-2026"})
    yield c, t, day, at
    c.__exit__(None, None, None)
    set_adapters({})
    asyncio.run(d.aclose())


def _watch(c, day, movie="MV168832", name="Train", **kw):
    return c.post("/api/watches", json={"source": "district", "city_code": "chennai", "city_name": "Chennai",
                                        "movie_query": name, "movie_id": movie, "movie_name": name,
                                        "venue_ids": ["1022274"], "date_from": day.isoformat(), **kw}).json()


def test_my_opening_is_one_card_with_its_bookable_shows(setup):
    c, t, day, at = setup
    w = _watch(c, day, language="Tamil")
    asyncio.run(Poller().poll_watch(w["id"]))
    f = c.get("/api/feed").json()
    assert f["premium"] is False and f["nearby"] is None
    [card] = f["mine"]
    assert card["movie_name"] == "Train" and card["venue_name"] == "PVR Palazzo" and card["day"] == day.isoformat()
    assert [(x["screen"], x["format"]) for x in card["shows"]] == [("AUDI 8", "2D"), ("AUDI 5", "IMAX 2D")]


def test_premium_sees_other_movies_newly_opening_at_their_theatre(setup):
    c, t, day, at = setup
    with Session(db.engine) as s:
        u = s.exec(select(User)).one()
        u.premium = True
        s.add(u)
        s.commit()
    w = _watch(c, day, movie="MV207332", name="Dune: Part Three")   # Dune isn't on sale yet
    asyncio.run(Poller().poll_watch(w["id"]))                      # first look: Train already there
    assert c.get("/api/feed").json()["nearby"] == []
    t.sessions.append(_session("3", 176276, at(13), lang="Hindi"))  # Ramayana opens
    from app.sources import get_adapter
    get_adapter("district")._cinema_days.clear()                   # the next check, >10 s later
    asyncio.run(Poller().poll_watch(w["id"]))
    [o] = c.get("/api/feed").json()["nearby"]
    assert o["movie_name"] == "Ramayana" and o["venue_name"] == "PVR Palazzo" and o["shows"][0]["language"] == "Hindi"
    asyncio.run(Poller().poll_watch(w["id"]))                      # seen again: still one opening
    with Session(db.engine) as s:
        assert len(s.exec(select(TheatreOpening)).all()) == 1


def test_past_dates_are_left_out(setup):
    c, t, day, at = setup
    w = _watch(c, day)
    asyncio.run(Poller().poll_watch(w["id"]))
    with Session(db.engine) as s:     # pretend the show date is over
        from app.models import ShowEvent
        for e in s.exec(select(ShowEvent)).all():
            e.show_datetime = now_ist() - timedelta(days=2)
            s.add(e)
        s.commit()
    assert c.get("/api/feed").json()["mine"] == []


def test_seat_releases_show_in_the_feed_with_live_counts(sender):
    from app.models import SeatSnapshot, SeatWatch
    from app.seats import SeatObserver

    c = TestClient(app)
    c.__enter__()
    try:
        c.post("/api/auth/register", json={"name": "Asha", "email": "asha@example.com", "password": "popcorn-2026"})
        when = now_ist() + timedelta(days=1)
        with Session(db.engine) as s:
            u = s.exec(select(User)).one()
            u.premium = True
            w = SeatWatch(user_id=u.id, city_code="chennai", movie_id="MV168832", movie_name="Train",
                          venue_id="1022274", venue_name="PVR Palazzo", session_id="42236", show_datetime=when,
                          screen="AUDI 8", format="2D", booking_url="https://www.district.in/movies/seat-layout/x")
            s.add(u)
            s.add(w)
            s.commit()
            wid = w.id
        assert c.get("/api/feed").json()["seats"] == []

        row = lambda r, free, total=32: {"area": "EL", "area_label": "ELITE", "row": r, "free": free, "total": total}  # noqa: E731
        with Session(db.engine) as s:   # row A is released (what the seat checker does)
            SeatObserver(wid).update(s, [row("A", 30), row("B", 3, 28)], [row("A", 30)])
            s.add(SeatSnapshot(source="district", venue_id="1022274", session_id="42236", show_datetime=when,
                               seat_rows=[row("A", 22), row("B", 3, 28)], rows_at=now_ist()))
            s.commit()
        [card] = c.get("/api/feed").json()["seats"]
        assert card["movie_name"] == "Train" and card["booking_url"].endswith("seat-layout/x")
        assert [(r["row"], r["free"], r["total"]) for r in card["rows"]] == [("A", 22, 32)]   # free *now*

        with Session(db.engine) as s:   # row A fills up again: the card goes
            snap = s.exec(select(SeatSnapshot)).one()
            snap.seat_rows = [row("A", 0), row("B", 3, 28)]
            s.add(snap)
            s.commit()
        assert c.get("/api/feed").json()["seats"] == []
    finally:
        c.__exit__(None, None, None)


def test_free_accounts_get_no_premium_sections(sender):
    c = TestClient(app)
    c.__enter__()
    try:
        c.post("/api/auth/register", json={"name": "Ravi", "email": "ravi@example.com", "password": "popcorn-2026"})
        f = c.get("/api/feed").json()
        assert f["premium"] is False and f["nearby"] is None and f["seats"] is None
    finally:
        c.__exit__(None, None, None)
