"""Premium seat-release alerts: exact-show picking, rare seat-map reads, one email per row."""

import asyncio
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import db
from app.config import settings
from app.main import app
from app.models import NotificationLog, SeatSnapshot, SeatWatch, User
from app.seats import (
    SeatChecker,
    counts_jumped,
    held_rows,
    in_classes,
    released_rows,
)
from app.sources import set_adapters
from app.sources.district import SeatArea, SeatRow, ShowSession, parse_seat_layout
from app.timeutil import now_ist


def row(r, free, total=28, area="EL", label="ELITE"):
    return {"area": area, "area_label": label, "row": r, "free": free, "total": total}


# --------------------------------------------------------------------------- pure logic

def test_held_and_released_rows():
    before = [row("A", 0, 32), row("B", 3), row("C", 24), row("D", 1, 2)]
    assert [r["row"] for r in held_rows(before)] == ["A", "B"]          # D is too small to count
    after = [row("A", 30, 32), row("B", 5), row("C", 28), row("D", 2, 2)]
    assert [r["row"] for r in released_rows(before, after)] == ["A"]    # B: two cancellations only
    assert released_rows(before, before) == []


def test_count_jump_trigger():
    assert not counts_jumped(None, {"EL": [10, 449]}, 8)
    assert not counts_jumped({"EL": [10, 449]}, {"EL": [14, 449]}, 8)
    assert counts_jumped({"EL": [10, 449]}, {"EL": [42, 449]}, 8)
    assert counts_jumped({"EL": [10, 449]}, {"EL": [10, 481]}, 8)       # the class got bigger


def test_class_filter_falls_back_to_all_rows():
    rows = [row("A", 0), row("Z", 0, area="BU", label="BUDGET")]
    assert [r["row"] for r in in_classes(rows, ["ELITE"])] == ["A"]
    assert [r["row"] for r in in_classes(rows, ["Recliner"])] == ["A", "Z"]


def test_seat_layout_parsing():
    data = {"seatLayout": {"colAreas": {"objArea": [{"AreaCode": "EL", "AreaDesc": "ELITE", "objRow": [
        {"PhyRowId": "A", "objSeat": [{"SeatStatus": "1"}] * 30 + [{"SeatStatus": "0"}] * 2},
        {"PhyRowId": "B", "objSeat": []},
    ]}]}}}
    assert parse_seat_layout(data) == [SeatRow(area="EL", area_label="ELITE", row="A", free=2, total=32)]


# --------------------------------------------------------------------------- a stand-in District

class FakeDistrict:
    """Shows and seat maps under the test's control; counts seat-map reads."""

    name, label = "district", "District"
    capabilities = frozenset({"strict_watch", "screens", "theatre_day", "seat_alerts"})

    def __init__(self):
        self.when = (now_ist() + timedelta(days=1)).replace(hour=20, minute=0, second=0, microsecond=0)
        self.free = 10                    # ELITE free seats on the theatre page
        self.rows = [row("A", 0, 32), row("B", 3), row("C", 24)]
        self.map_reads = 0
        self.gone = False
        self.sid = "42236"

    def show(self, sid=None, content="168832"):
        sid = sid or self.sid
        return ShowSession(session_id=sid, cinema_id="1022274", provider_id="1707", movie_code="OBDX1Z",
                           format_id="kdtls7xhl7m", content_id=content, movie_name="Train",
                           venue_name="PVR Palazzo, Chennai", show_datetime=self.when, screen="AUDI 8",
                           screen_label=None, format="2D", language="Tamil", enc_session_id="enc",
                           areas=(SeatArea("EL", "ELITE", self.free, 449, 183.8),))

    async def cinema_sessions(self, venue, day, city=None):
        self.page_reads = getattr(self, "page_reads", 0) + 1
        if getattr(self, "page_refused", False):
            from app.sources.base import SourceError
            raise SourceError("District refused the request (HTTP 403)", status_code=403, blocked=True)
        return [] if self.gone else [self.show(), self.show("42237", content="999")]

    async def seat_map(self, show):
        self.map_reads += 1
        if getattr(self, "map_refused", False):
            from app.sources.base import SourceError
            raise SourceError("District refused the seat map (HTTP 403)", status_code=403, blocked=True)
        return [SeatRow(**r) for r in self.rows]

    async def list_cities(self):
        return []

    async def aclose(self):
        return None


@pytest.fixture
def district(sender):
    d = FakeDistrict()
    set_adapters({"district": d})
    yield d
    set_adapters({})


def _client(premium=True, email="asha@example.com"):
    c = TestClient(app)
    c.__enter__()
    c.post("/api/auth/register", json={"name": "Asha", "email": email, "password": "popcorn-2026"})
    with Session(db.engine) as s:
        u = s.exec(select(User).where(User.email == email)).one()
        u.premium = premium
        s.add(u)
        s.commit()
    return c


def _body(district, **over):
    return {"city_code": "chennai", "city_name": "Chennai", "movie_id": "MV168832", "venue_id": "1022274",
            "day": district.when.date().isoformat(), "session_id": "42236", **over}


# --------------------------------------------------------------------------- API

def test_seat_alerts_are_premium_only(district):
    c = _client(premium=False)
    try:
        assert c.get("/api/auth/me").json()["premium"] is False
        r = c.get(f"/api/seat-shows?movie=MV168832&venue=1022274&day={district.when.date()}")
        assert r.status_code == 403 and "premium" in r.json()["detail"]
        assert c.post("/api/seat-watches", json=_body(district)).status_code == 403
    finally:
        c.__exit__(None, None, None)


def test_show_list_and_exact_show_validation(district):
    c = _client()
    try:
        shows = c.get(f"/api/seat-shows?movie=MV168832&venue=1022274&day={district.when.date()}").json()
        assert [x["session_id"] for x in shows] == ["42236"]               # only this movie's shows
        assert shows[0]["screen"] == "AUDI 8" and shows[0]["classes"][0]["label"] == "ELITE"
        # Every part must match District's live list.
        assert c.post("/api/seat-watches", json=_body(district, session_id="999")).status_code == 422
        assert c.post("/api/seat-watches", json=_body(district, movie_id="MV1")).status_code == 422
        assert c.post("/api/seat-watches", json=_body(district, seat_classes=["GOLD"])).status_code == 422
        w = c.post("/api/seat-watches", json=_body(district, seat_classes=["ELITE"])).json()
        # Screen, time and format come from District, not from the request.
        assert (w["screen"], w["format"], w["language"]) == ("AUDI 8", "2D", "Tamil")
        assert [r["row"] for r in w["held_rows"]] == ["A", "B"]             # first look at the seat map
        assert district.map_reads == 1
        assert c.post("/api/seat-watches", json=_body(district)).status_code == 409   # already following
    finally:
        c.__exit__(None, None, None)


def test_per_user_limit(district, monkeypatch):
    monkeypatch.setattr(settings, "seat_watches_per_user", 1)
    c = _client()
    try:
        assert c.post("/api/seat-watches", json=_body(district)).status_code == 201
        district.sid = "50000"                         # a second, different show
        r = c.post("/api/seat-watches", json=_body(district, session_id="50000"))
        assert r.status_code == 409 and "up to 1" in r.json()["detail"]
    finally:
        c.__exit__(None, None, None)


# --------------------------------------------------------------------------- the checker

def test_release_is_detected_rarely_and_emailed_once_to_each_follower(district, sender, monkeypatch):
    monkeypatch.setattr(settings, "seat_map_min_interval_seconds", 0)
    asha, ravi = _client(email="asha@example.com"), _client(email="ravi@example.com")
    try:
        asha.post("/api/seat-watches", json=_body(district))
        ravi.post("/api/seat-watches", json=_body(district))
        assert district.map_reads == 1                 # the second follower shares the first map
        sender.sent.clear()
        checker = SeatChecker()

        asyncio.run(checker.run())                     # counts unchanged: no seat-map read
        assert district.map_reads == 1

        district.free, district.rows = 42, [row("A", 30, 32), row("B", 3), row("C", 24)]
        asyncio.run(checker.run())                     # 32 more free seats: read the map
        assert district.map_reads == 2
        assert sorted(m.to[0] for m in sender.sent) == ["asha@example.com", "ravi@example.com"]
        assert "Row A released" in sender.sent[0].subject

        district.free += 10                            # another jump, same rows: no new email
        asyncio.run(checker.run())
        assert len(sender.sent) == 2
        with Session(db.engine) as s:
            assert s.exec(select(NotificationLog).where(NotificationLog.kind == "seat_release")).all()
            assert all(w.alerted_rows == ["EL:A"] for w in s.exec(select(SeatWatch)).all())
    finally:
        for c in (asha, ravi):
            c.__exit__(None, None, None)


def test_seat_map_reads_are_capped_per_show(district, sender, monkeypatch):
    monkeypatch.setattr(settings, "seat_map_min_interval_seconds", 3600)
    c = _client()
    try:
        c.post("/api/seat-watches", json=_body(district))
        checker = SeatChecker()
        district.free = 60
        asyncio.run(checker.run())
        assert district.map_reads == 1                 # too soon after the first read: wait
        with Session(db.engine) as s:
            snap = s.exec(select(SeatSnapshot)).one()
            assert snap.map_pending                    # remembered for later
            snap.rows_at = now_ist() - timedelta(hours=2)
            s.add(snap)
            s.commit()
        asyncio.run(checker.run())
        assert district.map_reads == 2
    finally:
        c.__exit__(None, None, None)


def test_cancelled_show_stops_the_alert(district, sender):
    c = _client()
    try:
        w = c.post("/api/seat-watches", json=_body(district)).json()
        district.gone = True
        asyncio.run(SeatChecker().run())
        latest = next(x for x in c.get("/api/seat-watches").json() if x["id"] == w["id"])
        assert not latest["active"] and latest["status"] == "show_gone"
        stopped = c.post(f"/api/seat-watches/{w['id']}/stop").json()
        assert stopped["status"] == "show_gone"        # already finished: left as is
        assert c.delete(f"/api/seat-watches/{w['id']}").status_code == 204
    finally:
        c.__exit__(None, None, None)


async def test_ticket_watches_and_seat_alerts_share_one_theatre_page(sender):
    """One theatre + date check feeds both the ticket watch and the seat alert observing it."""
    import json as _json
    import httpx
    from app.models import Watch
    from app.scheduler import Poller
    from app.sources.district import DistrictAdapter

    when = (now_ist() + timedelta(days=2)).replace(hour=20, minute=0, second=0, microsecond=0)
    day = when.date()
    session = {"sid": "42236", "cid": 1022274, "pid": 1707, "mid": "OBDX1Z", "fid": "kd", "contentId": 168832,
               "showTimeLocal": when.strftime("%Y-%m-%dT%H:%M:%S"), "scrnFmt": "2D", "lang": "Tamil",
               "audi": "AUDI 8", "encSessionId": "enc", "avail": 10, "total": 501,
               "areas": [{"code": "EL", "label": "ELITE", "sAvail": 10, "sTotal": 449, "price": 183.8}]}
    state = {"1022274": {"meta": {"cinema": {"name": "PVR Palazzo"}, "groupedMovies": [{"contentId": 168832, "name": "Train"}]},
                         "data": {"sessionDates": [day.isoformat()]}, "arrangedSessions": [{"sessions": [session]}]}}
    page = ('<script id="__NEXT_DATA__" type="application/json">'
            + _json.dumps({"props": {"pageProps": {"data": {"serverState": state}}}}) + "</script>")
    layout = {"seatLayout": {"colAreas": {"objArea": [{"AreaCode": "EL", "AreaDesc": "ELITE", "objRow": [
        {"PhyRowId": "A", "objSeat": [{"SeatStatus": "1"}] * 32}]}]}}}
    seen = []

    def handler(req: httpx.Request):
        seen.append(f"{req.method} {req.url.path}")
        if req.url.path == "/movies/cinema-CD1022274":
            return httpx.Response(200, text=page)
        if req.url.path.endswith("/select-seat"):
            return httpx.Response(200, json=layout)
        return httpx.Response(404)

    district = DistrictAdapter(min_interval=0, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    set_adapters({"district": district})
    try:
        with Session(db.engine) as s:
            u = User(email="both@example.com", name="Both", password_hash="x", premium=True)
            s.add(u)
            s.commit()
            s.refresh(u)
            # Hindi isn't listed yet, so this ticket watch keeps running (and keeps covering the theatre).
            t = Watch(user_id=u.id, source="district", city_code="chennai", movie_id="MV168832", movie_query="Train",
                      movie_name="Train", venue_ids=["1022274"], date_from=day, date_to=day, language="Hindi")
            seat = SeatWatch(user_id=u.id, city_code="chennai", movie_id="MV168832", movie_name="Train",
                             venue_id="1022274", venue_name="PVR Palazzo", session_id="42236", show_datetime=when,
                             format="2D")
            s.add(t)
            s.add(seat)
            s.commit()
            tid, sid = t.id, seat.id

        assert (await Poller().poll_watch(tid)).ok
        pages = [x for x in seen if x == "GET /movies/cinema-CD1022274"]
        assert len(pages) == 1                                   # one theatre page for both kinds
        with Session(db.engine) as s:
            sw = s.get(SeatWatch, sid)
            assert sw.last_checked_at is not None                # the seat alert was told too
            assert [r["row"] for r in sw.held_rows] == ["A"]

        before = list(seen)
        assert await SeatChecker().run() == 0                    # covered by the ticket check: skipped
        assert seen == before

        # Once no ticket watch covers that theatre and date, the seat timer checks it itself.
        with Session(db.engine) as s:
            t = s.get(Watch, tid)
            t.active = False
            s.add(t)
            s.commit()
        assert await SeatChecker().run() == 1
    finally:
        set_adapters({})
        await district.aclose()



def test_seats_are_still_alerted_when_the_seat_map_is_refused(district, sender, monkeypatch):
    monkeypatch.setattr(settings, "seat_map_min_interval_seconds", 0)
    asha, ravi = _client(email="asha@example.com"), _client(email="ravi@example.com")
    try:
        asha.post("/api/seat-watches", json=_body(district))
        ravi.post("/api/seat-watches", json=_body(district))
        sender.sent.clear()
        district.map_refused = True
        district.free = 42                       # 32 more ELITE seats on the theatre page
        asyncio.run(SeatChecker().run())
        subjects = sorted(m.subject for m in sender.sent)
        assert len(subjects) == 2 and all("32 more seats just opened (ELITE)" in x for x in subjects)
        w = asha.get("/api/seat-watches").json()[0]
        assert w["released_rows"][-1]["kind"] == "count" and "Couldn't read the seat map" in w["last_error"]
        with Session(db.engine) as s:
            u = s.exec(select(User).where(User.email == "asha@example.com")).one()
            from app.openings import seat_releases
            [card] = seat_releases(s, u)
        assert [(r["kind"], r["area"], r["free"], r["gained"]) for r in card["rows"]] == [("count", "ELITE", 42, 32)]
    finally:
        for c in (asha, ravi):
            c.__exit__(None, None, None)


def test_rows_found_later_update_the_card_without_a_second_email(district, sender, monkeypatch):
    monkeypatch.setattr(settings, "seat_map_min_interval_seconds", 0)
    c = _client()
    try:
        c.post("/api/seat-watches", json=_body(district))
        sender.sent.clear()
        checker = SeatChecker()
        district.map_refused, district.free = True, 42
        asyncio.run(checker.run())               # count-based alert
        assert len(sender.sent) == 1
        district.map_refused = False             # the seat map works again
        district.rows = [row("A", 30, 32), row("B", 3), row("C", 24)]
        checker.budget.backoff_until = 0
        asyncio.run(checker.run())               # rows read: same release, card only
        assert len(sender.sent) == 1
        with Session(db.engine) as s:
            u = s.exec(select(User)).one()
            from app.openings import seat_releases
            [card] = seat_releases(s, u)
        assert [(r["kind"], r["row"]) for r in card["rows"]] == [("row", "A")]   # row letters replace the count
    finally:
        c.__exit__(None, None, None)


def test_card_says_whether_the_seat_map_was_ever_read(district, sender):
    asha = _client()
    try:
        district.map_refused = True
        w = asha.post("/api/seat-watches", json=_body(district)).json()
        assert w["map_read"] is False            # card: "Watching seat counts"
    finally:
        asha.__exit__(None, None, None)
    bob = _client(email="bob@example.com")
    try:
        district.map_refused = False
        from app.seats import seat_checker
        seat_checker.budget.ok()                 # end the backoff the refusal started
        w = bob.post("/api/seat-watches", json=_body(district)).json()
        assert w["map_read"] is True
        assert bob.get("/api/seat-watches").json()[0]["map_read"] is True
    finally:
        bob.__exit__(None, None, None)


def test_checks_of_the_same_show_never_overlap(district, sender):
    """The seat timer and a new follower's first check can start together: the slow seat-map
    read must not let both save the show's first snapshot."""
    c = _client()
    try:
        c.post("/api/seat-watches", json=_body(district))
        with Session(db.engine) as s:
            for snap in s.exec(select(SeatSnapshot)).all():
                s.delete(snap)
            s.commit()
        slow_map = district.seat_map

        async def slow(show):
            await asyncio.sleep(0.05)
            return await slow_map(show)
        district.seat_map = slow
        checker = SeatChecker()
        subj = checker.subjects()[0]

        async def both():
            await asyncio.gather(checker.check(subj, force_map=True), checker.check(subj, force_map=True))
        asyncio.run(both())
        with Session(db.engine) as s:
            assert len(s.exec(select(SeatSnapshot)).all()) == 1
    finally:
        c.__exit__(None, None, None)


def test_seat_checks_wait_while_the_site_refuses_requests(district, sender):
    """A refusal during a seat check pauses the whole site (ticket checks too), and while it is
    paused no seat check reads the theatre page."""
    from app.models import SourceHealth
    c = _client()
    try:
        assert c.post("/api/seat-watches", json=_body(district)).status_code == 201
        checker = SeatChecker()
        district.page_refused = True
        asyncio.run(checker.run())                     # refused: the site is paused
        reads = district.page_reads
        with Session(db.engine) as s:
            h = s.get(SourceHealth, "district")
            assert h.backoff_until and h.backoff_until > now_ist() and h.degraded
            assert "refused" in s.exec(select(SeatWatch)).one().last_error
        asyncio.run(checker.run())                     # still paused: no request at all
        assert district.page_reads == reads
        with Session(db.engine) as s:
            assert "refusing requests for now" in s.exec(select(SeatWatch)).one().last_error
            h = s.get(SourceHealth, "district")        # the pause ends
            h.backoff_until = now_ist() - timedelta(seconds=1)
            s.add(h)
            s.commit()
        district.page_refused = False
        asyncio.run(checker.run())                     # reads again, and clears the site's error
        assert district.page_reads == reads + 1
        with Session(db.engine) as s:
            h = s.get(SourceHealth, "district")
            assert h.backoff_until is None and not h.degraded
    finally:
        c.__exit__(None, None, None)


def test_two_seat_alerts_at_a_time_unless_exempt(district, monkeypatch):
    assert settings.seat_watches_per_user == 2
    c = _client()
    try:
        assert c.get("/api/settings").json()["seat_watch_limit"] == 2
        for sid in ("42236", "50001"):
            district.sid = sid
            assert c.post("/api/seat-watches", json=_body(district, session_id=sid)).status_code == 201
        district.sid = "50002"
        r = c.post("/api/seat-watches", json=_body(district, session_id="50002"))
        assert r.status_code == 409
        assert "up to 2 shows for seat alerts" in r.json()["detail"] and "Stop one" in r.json()["detail"]
        monkeypatch.setattr(settings, "watch_limit_exempt_emails", "asha@example.com")
        assert c.get("/api/settings").json()["seat_watch_limit"] is None
        assert c.post("/api/seat-watches", json=_body(district, session_id="50002")).status_code == 201
    finally:
        c.__exit__(None, None, None)
