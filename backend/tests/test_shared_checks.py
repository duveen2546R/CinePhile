"""Observer pattern: watches on the same fetch target share one request per check."""

from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import db
from app.main import app
from app.models import ShowEvent, Watch
from app.scheduler import Poller, subject_job_id, subject_key
from app.sources.base import WatchSpec
from app.sources.district import DistrictAdapter

DUNE = {"source": "fake", "city_code": "MUMBAI", "movie_query": "Dune", "movie_id": "FAKE-DUNE3"}


def _user(name, email):
    c = TestClient(app)
    c.__enter__()
    assert c.post("/api/auth/register", json={"name": name, "email": email,
                                              "password": "popcorn-2026"}).status_code == 201
    return c


@pytest.fixture
def two_users(fake, sender):
    asha, ravi = _user("Asha", "asha@example.com"), _user("Ravi", "ravi@example.com")
    sender.sent.clear()
    yield asha, ravi
    for c in (asha, ravi):
        c.__exit__(None, None, None)


async def test_same_target_is_fetched_once_and_every_watcher_is_told(two_users, fake, sender):
    asha, ravi = two_users
    a = asha.post("/api/watches", json=DUNE).json()
    r = ravi.post("/api/watches", json=DUNE).json()
    poller = Poller()

    results = await poller.check_subject(subject_key("fake", WatchSpec(
        city_code="MUMBAI", movie_query="Dune", movie_id="FAKE-DUNE3", stop_when_open=True)))
    assert fake.polls["FAKE-DUNE3"] == 1                 # one request for both people
    assert set(results) == {a["id"], r["id"]} and all(x.ok for x in results.values())
    with Session(db.engine) as s:
        watches = s.exec(select(Watch)).all()
        assert all(w.last_movie_status == "bookable" and w.last_polled_at for w in watches)
        owners = {e.user_id for e in s.exec(select(ShowEvent)).all()}
    assert len(owners) == 2                                # each owner gets their own alert
    assert sorted(m.to[0] for m in sender.sent) == ["asha@example.com", "ravi@example.com"]


async def test_manual_check_updates_the_other_watchers_too(two_users, fake):
    asha, ravi = two_users
    a = asha.post("/api/watches", json=DUNE).json()
    ravi.post("/api/watches", json=DUNE).json()
    result = await Poller().poll_watch(a["id"], force=True)
    assert result.ok and fake.polls["FAKE-DUNE3"] == 1
    with Session(db.engine) as s:
        assert all(w.last_polled_at for w in s.exec(select(Watch)).all())


async def test_different_targets_are_fetched_separately(two_users, fake):
    asha, ravi = two_users
    a = asha.post("/api/watches", json=DUNE).json()
    r = ravi.post("/api/watches", json={**DUNE, "formats": ["IMAX"]}).json()  # fake reads every field
    poller = Poller()
    await poller.poll_watch(a["id"])
    await poller.poll_watch(r["id"])
    assert fake.polls["FAKE-DUNE3"] == 2


async def test_one_broken_watcher_does_not_block_the_others(two_users, fake, monkeypatch):
    asha, ravi = two_users
    a = asha.post("/api/watches", json=DUNE).json()
    r = ravi.post("/api/watches", json=DUNE).json()
    poller = Poller()
    real = poller._apply

    async def flaky(obs, source, snap):
        if obs.watch_id == a["id"]:
            raise RuntimeError("database said no")
        return await real(obs, source, snap)

    monkeypatch.setattr(poller, "_apply", flaky)
    results = await poller.poll_watch(r["id"])
    assert results.ok
    with Session(db.engine) as s:
        broken, fine = s.get(Watch, a["id"]), s.get(Watch, r["id"])
        assert "Couldn't save this check" in broken.last_error      # shown on its card
        assert fine.last_movie_status == "bookable" and fine.last_error is None


async def test_scheduler_runs_one_job_for_identical_watches(two_users):
    asha, ravi = two_users
    a = asha.post("/api/watches", json=DUNE).json()
    r = ravi.post("/api/watches", json=DUNE).json()
    poller = Poller()
    poller.scheduler.start()
    try:
        poller.sync_jobs()
        jobs = [j for j in poller.scheduler.get_jobs() if j.id.startswith("subject-")]
        assert len(jobs) == 1
        assert poller.job_for(a["id"]).id == poller.job_for(r["id"]).id == jobs[0].id
    finally:
        poller.shutdown()


def test_district_key_ignores_per_watch_filters():
    d = DistrictAdapter(min_interval=0)
    day = date(2026, 12, 16)
    base = dict(city_code="chennai", movie_query="Dune: Part Three", movie_id="MV207332",
                venue_ids=["1022274"], date_from=day, date_to=day)
    english = d.fetch_key(WatchSpec(**base, language="English", screens=["1022274:AUDI 5"]))
    tamil = d.fetch_key(WatchSpec(**base, language="Tamil", screens=[], watch_id=7))
    assert english == tamil                                  # same movie, date and theatre
    assert d.fetch_key(WatchSpec(**{**base, "date_from": date(2026, 12, 17),
                                    "date_to": date(2026, 12, 17)})) != english
    assert d.fetch_key(WatchSpec(**{**base, "venue_ids": ["1020778"]})) != english
    # A different movie at the same theatre on the same date shares the check too.
    assert d.fetch_key(WatchSpec(**{**base, "movie_id": "MV176276", "movie_query": "Ramayana"})) == english
    assert d.fetch_key(WatchSpec(**{**base, "venue_ids": ["2", "1"]})) == \
        d.fetch_key(WatchSpec(**{**base, "venue_ids": ["1", "2"]}))   # order doesn't matter
    assert subject_job_id(("district", english)) == subject_job_id(("district", tamil))


async def test_two_district_users_same_movie_date_theatre_share_requests(fake, sender):
    import httpx
    from app.sources import set_adapters
    from tests.test_district import DAY_SESSIONS, dated_cinema_page, movie_page

    seen = []

    def handler(req: httpx.Request):
        seen.append(str(req.url))
        if req.url.path.endswith("-movie-tickets-in-chennai-MV207332"):
            return httpx.Response(200, text=movie_page([], []))
        if req.url.path == "/movies/cinema-CD333":
            return httpx.Response(200, text=dated_cinema_page(
                333, ["2026-12-20"], DAY_SESSIONS, {"207332": "Dune: Part Three", "176276": "Ramayana"}))
        return httpx.Response(404)

    district = DistrictAdapter(min_interval=0, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    set_adapters({"district": district, "fake": fake})
    body = {"source": "district", "city_code": "chennai", "movie_query": "Dune: Part Three",
            "movie_id": "MV207332", "venue_ids": ["333"], "date_from": "2026-12-20"}
    asha, ravi, mira = (_user("Asha", "asha@example.com"), _user("Ravi", "ravi@example.com"),
                        _user("Mira", "mira@example.com"))
    try:
        a = asha.post("/api/watches", json={**body, "language": "English", "screens": ["333:AUDI 5"]}).json()
        r = ravi.post("/api/watches", json={**body, "language": "Hindi"}).json()
        m = mira.post("/api/watches", json={**body, "movie_id": "MV176276", "movie_query": "Ramayana"}).json()
        results = await Poller().poll_watch(a["id"])
        assert results.ok
        # One theatre page answers all three watches, even Mira's different movie.
        assert seen == ["https://www.district.in/movies/cinema-CD333?fromdate=2026-12-20"]
        with Session(db.engine) as s:
            assert s.get(Watch, a["id"]).last_movie_status == "bookable"     # English, AUDI 5: open
            assert s.get(Watch, r["id"]).last_movie_status == "open_at_theatre"  # no Hindi show yet
            ramayana = s.get(Watch, m["id"])
            assert ramayana.last_movie_status == "bookable" and ramayana.movie_name in (None, "Ramayana")
            assert s.get(Watch, a["id"]).last_show_count == 1                    # only Dune's AUDI 5 show
            opened = s.exec(select(ShowEvent).where(ShowEvent.kind == "booking_opened")).all()
            assert opened and all(e.venue_id == "333" and e.venue_name == "Big Screens, Chennai" for e in opened)
    finally:
        for c in (asha, ravi, mira):
            c.__exit__(None, None, None)
        await district.aclose()
