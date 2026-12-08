import asyncio
import json
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from app.sources.base import BOOKABLE, COMING_SOON, SourceError, WatchSpec
from app.sources.bookmyshow import (
    BookMyShowAdapter, parse_movie_links, parse_movie_page, parse_showtimes,
    parse_synopsis, parse_venues_page,
)

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr("app.sources.bookmyshow.now_ist", lambda: datetime(2026, 12, 5, 12))


def load(name):
    return json.loads((FIX / name).read_text())


def test_parse_synopsis_states():
    name, status, opts = parse_synopsis(load("bms_synopsis_coming_soon.json"))
    assert (name, status, opts) == ("Test Movie: Part One", COMING_SOON, {})
    name, status, opts = parse_synopsis(load("bms_synopsis_bookable.json"))
    assert status == BOOKABLE
    assert opts["English"] == [("2D", "ET00000001"), ("IMAX 3D", "ET00000002"), ("4DX 3D", "ET00000003")]
    assert opts["Hindi"] == [("2D", "ET00000011")]


def test_parse_showtimes():
    fmt = {"ET00000001": "2D", "ET00000002": "IMAX 3D", "ET00000003": "4DX 3D"}
    served, dates, shows = parse_showtimes(load("bms_showtimes_day1.json"), movie_id="ET00000001",
                                           movie_name="Test Movie", language="English",
                                           format_by_code=fmt)
    assert served == "20261217"
    assert dates == ["20261217", "20261218"]
    assert len(shows) == 4
    imax = [s for s in shows if s.format == "IMAX 3D"][0]
    assert imax.venue_name == "Test Cinema A: Andheri"
    assert imax.show_datetime.hour == 21
    assert imax.availability == "sold out"
    assert imax.booking_url.endswith("/buytickets/TSTA/20261217")


def test_parse_movie_links():
    html = '<a href="/movies/mumbai/avengers-doomsday/ET00439706">x</a>' * 2 + \
           '<a href="https://in.bookmyshow.com/movies/mumbai/train/ET00522201">'
    movies = parse_movie_links(html, BOOKABLE)
    assert [(m.id, m.name) for m in movies] == [("ET00439706", "Avengers Doomsday"),
                                               ("ET00522201", "Train")]


def _adapter(handler) -> BookMyShowAdapter:
    client = httpx.AsyncClient(base_url="https://in.bookmyshow.com",
                               transport=httpx.MockTransport(handler))
    return BookMyShowAdapter(min_interval=0, client=client)


async def test_fetch_shows_walks_every_date():
    calls = []

    def handler(req: httpx.Request):
        calls.append((req.url.path, dict(req.url.params)))
        if req.url.path.endswith("/regions"):
            return httpx.Response(200, json={"BookMyShow": {"TopCities": [
                {"RegionCode": "MUMBAI", "RegionName": "Mumbai", "RegionSlug": "mumbai"}]}})
        if "synopsis" in req.url.path:
            return httpx.Response(200, json=load("bms_synopsis_bookable.json"))
        day = req.url.params["dateCode"]
        return httpx.Response(200, json=load("bms_showtimes_day2.json" if day == "20261218"
                                                else "bms_showtimes_day1.json"))

    a = _adapter(handler)
    spec = WatchSpec(city_code="MUMBAI", movie_query="test", movie_id="ET00000001",
                     language="English", date_from=date(2026, 12, 17))
    snap = await a.fetch_shows(spec)
    assert snap.movie_status == BOOKABLE
    assert snap.movie_name == "Test Movie: Part One"
    assert len(snap.shows) == 5  # 4 on day 1 + 1 on day 2
    show_calls = [p for path, p in calls if "showtimes" in path]
    assert [p["dateCode"] for p in show_calls] == ["20261217", "20261218"]
    assert all(p["language"] == "english" for p in show_calls)  # Hindi skipped by filter
    await a.aclose()


@pytest.mark.parametrize("venue, expected_dates", [
    ("TSTA", ["20261217"]),
    ("NO_MATCH", ["20261217", "20261218"]),
])
async def test_booking_monitor_stops_only_after_a_matching_booking(venue, expected_dates):
    dates = []

    def handler(req):
        if req.url.path.endswith("/regions"):
            return httpx.Response(200, json={"BookMyShow": {"TopCities": [
                {"RegionCode": "MUMBAI", "RegionName": "Mumbai", "RegionSlug": "mumbai"}]}})
        if "synopsis" in req.url.path:
            return httpx.Response(200, json=load("bms_synopsis_bookable.json"))
        day = req.url.params["dateCode"]
        dates.append(day)
        return httpx.Response(200, json=load(
            "bms_showtimes_day2.json" if day == "20261218" else "bms_showtimes_day1.json"))

    a = _adapter(handler)
    try:
        snap = await a.fetch_shows(WatchSpec(
            city_code="MUMBAI", movie_query="Test Movie", movie_id="ET00000001",
            venue_ids=[venue], formats=["IMAX"], language="English",
            date_from=date(2026, 12, 17), stop_when_open=True,
        ))
        assert dates == expected_dates
        assert snap.movie_status == BOOKABLE
    finally:
        await a.aclose()


async def test_cloudflare_block_is_reported_not_evaded():
    def handler(req):
        return httpx.Response(403, headers={"server": "cloudflare", "content-type": "text/html"},
                              text="<html>Attention Required</html>")

    a = _adapter(handler)
    with pytest.raises(SourceError) as ei:
        await a.fetch_shows(WatchSpec(city_code="MUMBAI", movie_query="x", movie_id="ET00000001"))
    assert ei.value.blocked and ei.value.status_code == 403
    await a.aclose()


def page_state(key, data):
    return '<script>window.__INITIAL_STATE__ = ' + json.dumps({
        key: {"queries": {"request": {"data": data}}}
    }) + ';</script>'


def listing_page(title="Test Movie: Part One", upcoming=False):
    return page_state("exploreApi", {"listings": [{"cards": [{
        "ctaUrl": "/movies/bengaluru/test-movie/ET00000001",
        "styleId": "listings-event-card-style" if upcoming else "listings-movie-card-style",
        "text": [{"components": [{"text": text}]} for text in
                 [title, "Mystery/Thriller" if upcoming else "UA16+",
                  "560+ Likes" if upcoming else "English, Telugu"]],
        "analytics": {"language": "malayalam" if upcoming else "english"},
    }]}]})


def cinema_page():
    return page_state("fetchVenuesListingApi", {"error": {}, "venues": [
        {"VenueCode": "TSTA", "VenueName": "Test Cinema: Main Road",
         "VenueAddress": "Main Road, Bengaluru", "availableEventFormats": "2D|IMAX 3D"},
        {"VenueCode": "TSTB", "VenueName": "Another Cinema"},
        {"VenueCode": "TSTA", "VenueName": "Test Cinema: Main Road"},
        {"VenueName": "Missing code"},
    ]})


def test_listing_metadata_uses_titles_and_not_upcoming_like_counts():
    movie = parse_movie_page(listing_page(), BOOKABLE)[0]
    assert movie.name == "Test Movie: Part One"
    assert movie.languages == ("English", "Telugu") and movie.censor == "UA16+"
    assert movie.url == "https://in.bookmyshow.com/movies/bengaluru/test-movie/ET00000001"
    upcoming = parse_movie_page(listing_page(upcoming=True), COMING_SOON)[0]
    assert upcoming.languages == ("Malayalam",) and upcoming.censor is None
    with pytest.raises(SourceError):
        parse_movie_page("<html>unexpected page</html>", BOOKABLE)
    with pytest.raises(SourceError):
        parse_venues_page("<html>unexpected page</html>", "bengaluru")


async def test_cities_movies_and_theatres_use_real_slugs_and_cache():
    calls = []

    def handler(req):
        calls.append(req.url.path)
        if req.url.path.endswith("/regions"):
            return httpx.Response(200, json={"BookMyShow": {
                "TopCities": [{"RegionCode": "BANG", "RegionName": "Bengaluru", "RegionSlug": "bengaluru"}],
                "OtherCities": [{"RegionCode": "TIRU", "RegionName": "Tirupati", "RegionSlug": "tirupati"}],
            }})
        if req.url.path == "/bengaluru/cinemas":
            return httpx.Response(200, text=cinema_page())
        if req.url.path.startswith("/explore/"):
            upcoming = "upcoming" in req.url.path
            # A duplicate in upcoming must not override an on-sale entry.
            return httpx.Response(200, text=listing_page(upcoming=upcoming))
        raise AssertionError(req.url)

    a = _adapter(handler)
    try:
        cities = await a.list_cities()
        assert [(c.code, c.popular) for c in cities] == [("BANG", True), ("TIRU", False)]
        stamp, movies = await a.list_movies("BANG")
        assert [(m.id, m.status) for m in movies] == [("ET00000001", BOOKABLE)]
        assert await a.list_movies("BANG") == (stamp, movies)
        assert await a.search_movies("BANG", "part one") == movies
        venues = await a.list_venues("BANG")
        assert [(v.id, v.name) for v in venues] == [("TSTB", "Another Cinema"), ("TSTA", "Test Cinema: Main Road")]
        assert venues[1].url.endswith("/cinemas/bengaluru/test-cinema-main-road/buytickets/TSTA")
        assert await a.list_venues("BANG") == venues
        assert calls == ["/api/explore/v1/discover/regions", "/explore/movies-bengaluru",
                         "/explore/upcoming-movies-bengaluru", "/bengaluru/cinemas"]
        await a.list_movies("BANG", max_age=0)
        assert len(calls) == 6
    finally:
        await a.aclose()


async def test_fallback_cities_keep_valid_slugs_and_retry_later():
    a = _adapter(lambda req: httpx.Response(403))
    try:
        assert (await a.list_cities())[0].popular
        assert a._slug("BANG") == "bengaluru"
        assert a._slug("NCR") == "national-capital-region-ncr"
    finally:
        await a.aclose()


async def test_success_status_html_challenge_is_reported_as_blocked():
    a = _adapter(lambda req: httpx.Response(
        200, text='<html><title>Just a moment...</title></html>',
        headers={"content-type": "text/html"},
    ))
    try:
        with pytest.raises(SourceError) as error:
            await a.list_movies("MUMBAI")
        assert error.value.blocked
    finally:
        await a.aclose()


async def test_redirected_show_date_does_not_leak_outside_watch_range():
    calls = []

    def handler(req):
        if req.url.path.endswith("/regions"):
            return httpx.Response(200, json={"BookMyShow": {"TopCities": [
                {"RegionCode": "MUMBAI", "RegionName": "Mumbai", "RegionSlug": "mumbai"}]}})
        if "synopsis" in req.url.path:
            return httpx.Response(200, json=load("bms_synopsis_bookable.json"))
        calls.append(req.url.params["dateCode"])
        payload = load("bms_showtimes_day1.json" if len(calls) == 1 else "bms_showtimes_day2.json")
        return httpx.Response(200, json=payload)

    a = _adapter(handler)
    try:
        snap = await a.fetch_shows(WatchSpec(
            city_code="MUMBAI", movie_query="test", movie_id="ET00000001",
            language="English", date_from=date(2026, 12, 18), date_to=date(2026, 12, 18),
        ))
        # The response serves 17 Dec, though 18 Dec was requested. Don't leak
        # these shows or loop on the same request; retain the advertised city dates.
        assert calls == ["20261218"]
        assert snap.shows == []
        assert snap.open_dates == [date(2026, 12, 17), date(2026, 12, 18)]
    finally:
        await a.aclose()


async def test_http_transport_handles_decoded_body_cookies_and_errors(monkeypatch):
    from curl_cffi.requests import Headers, RequestsError
    from app.sources import bookmyshow_http

    class Session:
        def __init__(self, **kwargs):
            self.calls = 0
            self.closed = False

        async def request(self, method, url, **kwargs):
            assert "user-agent" not in kwargs["headers"]
            self.calls += 1
            if self.calls == 3:
                raise RequestsError("network unavailable")
            class Response:
                status_code = 200
                headers = Headers({"content-encoding": "gzip", "content-length": "999",
                                   "content-type": "application/json", "set-cookie": "visitor=test; Path=/"})
                content = b'{"ok":true}'  # curl already decoded the gzip body
            return Response()

        async def close(self):
            self.closed = True

    monkeypatch.setattr(bookmyshow_http, "AsyncSession", Session)
    transport = bookmyshow_http.BookMyShowTransport()
    async with httpx.AsyncClient(transport=transport) as client:
        assert (await client.get("https://in.bookmyshow.com/test")).json() == {"ok": True}
        session = transport._session
        assert client.cookies["visitor"] == "test"
        assert (await client.get("https://in.bookmyshow.com/test")).status_code == 200
        assert transport._session is session
        with pytest.raises(httpx.RequestError):
            await client.get("https://in.bookmyshow.com/test")
    assert session.closed


def venue_day_page(open_day: bool, day: date = date(2026, 12, 8)):
    """A theatre page for `day` built from the real 8 Dec fixture: that date's shows once it is
    on sale; before that, BookMyShow serves the theatre's first open date (the day before)."""
    code, before = f"{day:%Y%m%d}", f"{day - timedelta(days=1):%Y%m%d}"
    data = json.loads(json.dumps(load("bms_venue_day.json")).replace("20261208", code))
    if not open_day:
        data["ShowDatesArray"] = [{"DateCode": before}]
        for event in data["showDetailsTransformed"]["Event"]:
            for child in event["ChildEvents"]:
                for st in child["ShowTimes"]:
                    st["ShowDateTime"] = before + st["ShowDateTime"][8:]
                    st["ShowDateCode"] = before
    return '<script>window.__INITIAL_STATE__ = ' + json.dumps({"venueShowtimesFunctionalApi": {
        "queries": {f"getShowtimesByVenue-ACAS-{code}": {"data": data}}}}) + ';</script>'


def test_bookmyshow_strict_watch_alerts_once_when_the_theatre_opens_the_date(fake, sender):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.sources import set_adapters

    from app.timeutil import now_ist as real_now_ist
    day = real_now_ist().date() + timedelta(days=3)  # the scheduler's real clock must not expire it
    released = False
    pages = []

    def handler(req):
        if req.url.path.endswith("/regions"):
            return httpx.Response(200, json={"BookMyShow": {"TopCities": [
                {"RegionCode": "HYD", "RegionName": "Hyderabad", "RegionSlug": "hyderabad"}]}})
        if req.url.path == "/hyderabad/cinemas":
            return httpx.Response(200, text=page_state("fetchVenuesListingApi", {"error": {}, "venues": [
                {"VenueCode": "ACAS", "VenueName": "AAA Cinemas: Ameerpet"}]}))
        if "/buytickets/ACAS/" in req.url.path:
            pages.append(req.url.path)
            return httpx.Response(200, text=venue_day_page(released, day))
        if "synopsis" in req.url.path:
            return httpx.Response(200, json={"meta": {"event": {"eventCode": "ET00472260",
                                                                "eventGroupCode": "EG00469786"}}})
        raise AssertionError(f"unexpected request {req.url}")

    adapter = _adapter(handler)
    set_adapters({"bookmyshow": adapter})
    with TestClient(app) as client:
        assert client.post("/api/auth/register", json={
            "name": "Asha", "email": "asha@example.com", "password": "popcorn-2026",
        }).status_code == 201
        sender.sent.clear()
        body = {"source": "bookmyshow", "city_code": "HYD", "movie_query": "Vrushakarma",
                "movie_id": "ET00472260", "venue_ids": ["ACAS"], "date_from": day.isoformat()}
        # Strict like District: a date and a theatre are required, format names are dropped.
        assert client.post("/api/watches", json={**body, "venue_ids": []}).status_code == 422
        response = client.post("/api/watches", json={**body, "formats": ["IMAX"]})
        assert response.status_code == 201
        w = response.json()
        assert w["strict"] and w["formats"] == [] and w["date_to"] == day.isoformat()
        path = f"/api/watches/{w['id']}/poll"
        baseline = client.post(path).json()
        assert baseline["ok"] and baseline["new_events"] == []
        assert baseline["movie_status"] != "bookable"
        released = True
        adapter._cinema_days.clear()                         # the next check, >10 s later
        result = client.post(path).json()
        assert result["ok"] and result["movie_status"] == "bookable" and result["show_count"] >= 1
        assert "booking_opened" in [e["kind"] for e in result["new_events"]]
        adapter._cinema_days.clear()
        assert client.post(path).json()["new_events"] == []
        assert len(sender.sent) == 1
        assert sender.sent[0].to == ["asha@example.com"]
        assert "bookmyshow.com" in sender.sent[0].html and "Book on BookMyShow" in sender.sent[0].html
        assert all(p.endswith(f"/buytickets/ACAS/{day:%Y%m%d}") for p in pages)
        latest = client.get(f"/api/watches/{w['id']}").json()["latest_shows"]
        assert latest and {s["screen"] for s in latest} <= {"SCREEN 1", "SCREEN 3"}
        assert all("/seat-layout/ET00472260/ACAS/" in s["booking_url"] for s in latest)
        # Screens seen on the page are remembered for the screen picker.
        options = client.get("/api/sources/bookmyshow/watch-options?city=HYD&venues=ACAS").json()
        assert [s["name"] for s in options["screens"]] == ["SCREEN 1", "SCREEN 3", "SCREEN 4", "SCREEN 5"]
        assert "Telugu" in options["languages"]


# --------------------------------------------------------------------------- strict watches


def test_parse_venue_day_reads_every_movie_with_screens_and_seat_links():
    from app.sources.bookmyshow import parse_venue_day
    dates, shows = parse_venue_day(load("bms_venue_day.json"), "ACAS", region_slug="hyderabad")
    assert date(2026, 12, 8) in dates and date(2026, 12, 16) in dates
    assert {s.movie_id for s in shows} == {"EG00479817", "EG00469786", "EG00499608"}  # one id per movie
    vrusha = [s for s in shows if s.movie_id == "EG00469786"]
    assert vrusha[0].movie_name == "Vrushakarma" and vrusha[0].language == "Telugu"
    assert {s.screen for s in vrusha} == {"SCREEN 1", "SCREEN 3"}
    assert vrusha[0].venue_name == "AAA Cinemas: Ameerpet"
    assert vrusha[0].booking_url.startswith(
        "https://in.bookmyshow.com/movies/hyderabad/seat-layout/ET00472260/ACAS/")
    assert all(s.availability in {"available", "filling fast", "almost full", "sold out"} for s in shows)


def test_listing_cards_give_posters_and_movie_groups():
    groups = {}
    page = page_state("exploreApi", {"listings": [{"cards": [{
        "id": "EG00437704", "ctaUrl": "https://in.bookmyshow.com/movies/hyderabad/avengers-doomsday/ET00439706",
        "styleId": "listings-movie-card-style",
        "image": {"url": "https://assets-in.bmscdn.com/discovery-catalog/events/tr:w-400,h-600,l-text,ie-x/et00439706-abc-portrait.jpg"},
        "text": [{"components": [{"text": t}]} for t in ["Avengers: Doomsday", "UA16+", "English"]]}]}]})
    movie = parse_movie_page(page, BOOKABLE, groups)[0]
    assert movie.poster == ("https://assets-in.bmscdn.com/discovery-catalog/events/tr:w-400,h-600,bg-CCCCCC/"
                            "et00439706-abc-portrait.jpg")
    assert groups == {"ET00439706": "EG00437704"}


async def test_strict_watches_share_one_theatre_check_and_narrow_to_their_movie():
    from app.scheduler import subject_key, theatre_day_of

    def handler(req):
        if req.url.path.endswith("/regions"):
            return httpx.Response(200, json={"BookMyShow": {"TopCities": [
                {"RegionCode": "HYD", "RegionName": "Hyderabad", "RegionSlug": "hyderabad"}]}})
        return httpx.Response(200, text=venue_day_page(True))

    a = _adapter(handler)
    vrusha = WatchSpec("HYD", "Vrushakarma", movie_id="ET00472260", venue_ids=["ACAS"],
                       date_from=date(2026, 12, 8), date_to=date(2026, 12, 8), language="Telugu")
    eetha = WatchSpec("HYD", "Eetha", movie_id="ET00502500", venue_ids=["ACAS"],
                      date_from=date(2026, 12, 8), date_to=date(2026, 12, 8))
    assert a.fetch_key(vrusha) == a.fetch_key(eetha) == ("HYD", "theatre-day", date(2026, 12, 8), ("ACAS",))
    legacy = WatchSpec("HYD", "Vrushakarma", movie_id="ET00472260", venue_ids=["ACAS"],
                       date_from=date(2026, 12, 8), date_to=date(2026, 12, 9))
    assert a.fetch_key(legacy)[1] != "theatre-day"  # old flexible watches keep the movie-wide check
    two_theatres = WatchSpec("HYD", "Vrushakarma", movie_id="ET00472260", venue_ids=["ACAS", "PTTH"],
                             date_from=date(2026, 12, 8), date_to=date(2026, 12, 8))
    open_ended = WatchSpec("HYD", "Vrushakarma", movie_id="ET00472260", venue_ids=["ACAS"],
                           date_from=date(2026, 12, 8))
    no_movie = WatchSpec("HYD", "Vrushakarma", venue_ids=["ACAS"],
                         date_from=date(2026, 12, 8), date_to=date(2026, 12, 8))
    from app.sources.base import default_fetch_key
    for spec in (legacy, two_theatres, open_ended, no_movie):
        assert a.fetch_key(spec) == default_fetch_key(spec)
    snap = await a.fetch_shows(vrusha)
    assert snap.all_movies and set(snap.venue_screens["ACAS"][1][0]) == {"name", "label", "formats"}
    mine = await a.narrow_snapshot(snap, vrusha)
    assert mine.movie_status == BOOKABLE and mine.movie_id == "ET00472260"
    assert {s.movie_name for s in mine.shows} == {"Vrushakarma"}
    assert mine.venue_open_dates == {"ACAS": snap.venue_open_dates["ACAS"]}
    other = await a.narrow_snapshot(snap, eetha)
    assert {s.movie_name for s in other.shows} == {"Eetha"}
    assert a.movie_key("ET00472260") == "EG00469786"  # learnt from the theatre page
    from app.sources import set_adapters
    set_adapters({"bookmyshow": a})
    try:
        assert theatre_day_of(subject_key("bookmyshow", vrusha)) == (date(2026, 12, 8), ("ACAS",))
    finally:
        set_adapters({})
    await a.aclose()


async def test_a_date_not_on_sale_yet_never_counts_the_first_open_date():
    def handler(req):
        if req.url.path.endswith("/regions"):
            return httpx.Response(200, json={"BookMyShow": {"TopCities": [
                {"RegionCode": "HYD", "RegionName": "Hyderabad", "RegionSlug": "hyderabad"}]}})
        return httpx.Response(200, text=venue_day_page(False))  # serves 7 Dec for an 8 Dec request

    a = _adapter(handler)
    spec = WatchSpec("HYD", "Vrushakarma", movie_id="ET00472260", venue_ids=["ACAS"],
                     date_from=date(2026, 12, 8), date_to=date(2026, 12, 8))
    mine = await a.narrow_snapshot(await a.fetch_shows(spec), spec)
    assert mine.shows == [] and mine.movie_status == COMING_SOON
    await a.aclose()


def test_bookmyshow_theatre_openings_skip_your_own_movie(sender):
    """A new movie at the watched theatre + date is recorded once and shown in the premium
    feed; the watched movie (listed under its EG group id) is not."""
    from fastapi.testclient import TestClient
    from sqlmodel import Session, select
    from app import db
    from app.main import app
    from app.models import User, Watch
    from app.openings import nearby_openings, record_openings
    from app.sources import set_adapters
    from app.sources.bookmyshow import parse_venue_day
    from app.sources.base import ShowSnapshot
    from app.timeutil import now_ist as real_now_ist

    a = _adapter(lambda req: httpx.Response(404))
    a._groups["ET00472260"] = "EG00469786"
    set_adapters({"bookmyshow": a})
    with TestClient(app) as client:
        client.post("/api/auth/register", json={"name": "Asha", "email": "asha@example.com",
                                                "password": "popcorn-2026"})
        _, shows = parse_venue_day(load("bms_venue_day.json"), "ACAS", region_slug="hyderabad")
        day = real_now_ist().date() + timedelta(days=2)
        moved = [replace(sh, show_datetime=sh.show_datetime.replace(year=day.year, month=day.month, day=day.day))
                 for sh in shows]
        first = [s for s in moved if s.movie_id == "EG00469786"]
        with Session(db.engine) as s:
            user = s.exec(select(User)).first()
            s.add(Watch(user_id=user.id, source="bookmyshow", city_code="HYD", movie_query="Vrushakarma",
                        movie_id="ET00472260", venue_ids=["ACAS"], date_from=day, date_to=day))
            s.commit()
            assert record_openings(s, "bookmyshow", day, ("ACAS",), ShowSnapshot(BOOKABLE, shows=first)) == []
            found = record_openings(s, "bookmyshow", day, ("ACAS",), ShowSnapshot(BOOKABLE, shows=moved))
            assert {o.movie_name for o in found} == {"AOT - Aakasamlo Oka Tara", "Eetha"}
            feed = nearby_openings(s, user)
            assert {o["movie_name"] for o in feed} == {"AOT - Aakasamlo Oka Tara", "Eetha"}
            assert all(o["source"] == "bookmyshow" for o in feed)
    set_adapters({})


# --------------------------------------------------------------------------- seat alerts


def encrypt_layout(text: str) -> str:
    """What BookMyShow sends: the seat string, AES-CBC encrypted with its seat-page key."""
    import base64
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from app.sources.bookmyshow import SEAT_LAYOUT_KEY
    p = padding.PKCS7(128).padder()
    data = p.update(text.encode()) + p.finalize()
    e = Cipher(algorithms.AES(SEAT_LAYOUT_KEY), modes.CBC(bytes(16))).encryptor()
    return base64.b64encode(e.update(data) + e.finalize()).decode()


def layout(b_free: bool) -> str:
    """Two classes: GOLD row B held back (all sold) until b_free, then open again."""
    a = ":".join(f"A1{i:02d}+{i:02d}" for i in range(1, 11))
    b = ":".join(f"B{'1' if b_free else '2'}{i:02d}+{i:02d}" for i in range(1, 11))
    c = ":".join(f"B1{i:02d}+{i:02d}" if i > 2 else f"B2{i:02d}+{i:02d}" for i in range(1, 11))
    return (f"SEMI RECLINERS:A:0000000005:1:N:0|GOLD:B:0000000003:2:N:0||"
            f"1:A:{a}:A000+00|2:-:B000+00|3:B:{b}|4:C:{c}")


def test_real_seat_map_decodes_into_rows():
    from app.sources.bookmyshow import decrypt_seat_layout, parse_seat_layout_string
    rows = parse_seat_layout_string(decrypt_seat_layout(load("bms_seat_layout.json")["BookMyShow"]["strData"]))
    assert rows[0].area_label == "SEMI RECLINERS" and rows[0].row == "A" and rows[0].total == 17
    assert {r.area_label for r in rows} == {"SEMI RECLINERS", "GOLD"}
    assert all(0 <= r.free <= r.total for r in rows)


def test_seat_string_rows_skip_gaps_and_spacer_rows():
    from app.sources.bookmyshow import parse_seat_layout_string
    rows = {(r.area_label, r.row): (r.free, r.total) for r in parse_seat_layout_string(layout(False))}
    assert rows == {("SEMI RECLINERS", "A"): (10, 10), ("GOLD", "B"): (0, 10), ("GOLD", "C"): (8, 10)}


def test_bookmyshow_seat_alert_reads_the_map_and_emails_a_released_row(sender, monkeypatch):
    from fastapi.testclient import TestClient
    from sqlmodel import Session, select
    from app import db
    from app.config import settings
    from app.main import app
    from app.models import User
    from app.seats import SeatChecker
    from app.sources import set_adapters
    from app.timeutil import now_ist as real_now_ist

    day = real_now_ist().date() + timedelta(days=3)
    state = {"b_free": False, "maps": 0}

    def handler(req):
        if req.url.path.endswith("/regions"):
            return httpx.Response(200, json={"BookMyShow": {"TopCities": [
                {"RegionCode": "HYD", "RegionName": "Hyderabad", "RegionSlug": "hyderabad"}]}})
        if "/buytickets/ACAS/" in req.url.path:
            return httpx.Response(200, text=venue_day_page(True, day))
        if "synopsis" in req.url.path:
            return httpx.Response(200, json={"meta": {"event": {"eventCode": "ET00472260",
                                                                "eventGroupCode": "EG00469786"}}})
        if req.url.host == "services-in.bookmyshow.com":
            body = req.content.decode()
            assert "GETSEATLAYOUT" in body and 'name="lngTransactionIdentifier"\r\n\r\n0' in body
            state["maps"] += 1
            return httpx.Response(200, json={"BookMyShow": {"blnSuccess": "true",
                                                            "strData": encrypt_layout(layout(state["b_free"]))}})
        raise AssertionError(f"unexpected request {req.url}")

    monkeypatch.setattr(settings, "bms_seat_map_min_interval_seconds", 0)
    adapter = _adapter(handler)
    set_adapters({"bookmyshow": adapter})
    c = TestClient(app)
    c.__enter__()
    try:
        c.post("/api/auth/register", json={"name": "Asha", "email": "asha@example.com", "password": "popcorn-2026"})
        with Session(db.engine) as s:
            u = s.exec(select(User)).one()
            u.premium = True
            s.add(u)
            s.commit()
        shows = c.get(f"/api/seat-shows?movie=ET00472260&venue=ACAS&day={day}&source=bookmyshow&city=HYD").json()
        assert shows and all(s["classes"] for s in shows)
        assert shows[0]["classes"][0]["free"] is None and shows[0]["classes"][0]["availability"]
        sender.sent.clear()
        r = c.post("/api/seat-watches", json={"source": "bookmyshow", "city_code": "HYD", "city_name": "Hyderabad",
                                               "movie_id": "ET00472260", "venue_id": "ACAS", "day": day.isoformat(),
                                               "session_id": shows[0]["session_id"]})
        assert r.status_code == 201, r.text
        w = r.json()
        assert w["source"] == "bookmyshow" and w["map_read"] and state["maps"] == 1
        assert [h["row"] for h in w["held_rows"]] == ["B"]                # GOLD row B is held back
        assert "/seat-layout/ET00472260/ACAS/" in w["booking_url"]

        checker = SeatChecker()
        adapter._cinema_days.clear()
        asyncio.run(checker.run())                                           # no change: no email
        assert state["maps"] == 2 and sender.sent == []

        state["b_free"] = True
        adapter._cinema_days.clear()
        asyncio.run(checker.run())                                           # row B opens up
        assert len(sender.sent) == 1
        assert "Row B released" in sender.sent[0].subject
        assert "Pick your seats on BookMyShow" in sender.sent[0].html
        from app.theatres import known_screens          # the seat checks stored the screens too
        with Session(db.engine) as s:
            assert {x["name"] for x in known_screens(s, "bookmyshow", ["ACAS"])} >= {"SCREEN 1", "SCREEN 3"}
    finally:
        c.__exit__(None, None, None)
        set_adapters({})


def test_greyed_out_dates_are_not_on_sale_and_premium_formats_label_the_screen():
    from app.sources.bookmyshow import parse_venue_day
    data = load("bms_venue_day.json")
    data["ShowDatesArray"] = [{"DateCode": "20261208", "isDisabled": False},
                              {"DateCode": "20261210", "isDisabled": True}]
    child = data["showDetailsTransformed"]["Event"][0]["ChildEvents"][0]
    child["EventDimension"] = "EPIQ 3D"
    dates, shows = parse_venue_day(data, "ACAS", region_slug="hyderabad")
    assert dates == {date(2026, 12, 8)}
    epiq = [s for s in shows if s.format == "EPIQ 3D"]
    assert epiq and all(s.screen_label == "EPIQ" for s in epiq)
    assert all(s.screen_label is None for s in shows if s.format == "2D")


async def test_screen_list_reads_the_next_open_dates_too():
    """A hall with no show today (an EPIQ screen) must still be offered in the form."""
    asked = []

    def handler(req):
        if req.url.path.endswith("/regions"):
            return httpx.Response(200, json={"BookMyShow": {"TopCities": [
                {"RegionCode": "HYD", "RegionName": "Hyderabad", "RegionSlug": "hyderabad"}]}})
        code = req.url.path.rsplit("/", 1)[-1]
        asked.append(code)
        data = load("bms_venue_day.json")
        data["ShowDatesArray"] = [{"DateCode": "20261205"}, {"DateCode": "20261208"}]
        text = json.dumps(data)
        if code == "20261205":  # today: only SCREEN 1
            data = json.loads(text.replace("20261208", "20261205"))
            data["ShowDatesArray"] = [{"DateCode": "20261205"}, {"DateCode": "20261208"}]
            for e in data["showDetailsTransformed"]["Event"]:
                for c in e["ChildEvents"]:
                    c["ShowTimes"] = [st for st in c["ShowTimes"] if st["ScreenName"] == "SCREEN 1"]
        return httpx.Response(200, text='<script>window.__INITIAL_STATE__ = ' + json.dumps(
            {"venueShowtimesFunctionalApi": {"queries": {f"getShowtimesByVenue-ACAS-{code}": {"data": data}}}}) + ';</script>')

    a = _adapter(handler)
    screens, _, _ = await a.theatre_options("ACAS", city="HYD")
    assert asked == ["20261205", "20261208"]
    assert [s["name"] for s in screens] == ["SCREEN 1", "SCREEN 3", "SCREEN 4", "SCREEN 5"]
    await a.aclose()


def test_only_hall_formats_label_a_screen():
    from app.sources.bookmyshow import _premium_label
    assert _premium_label("IMAX 3D") == "IMAX" and _premium_label("EPIQ 3D") == "EPIQ"
    assert _premium_label("MS - Inf Vsn 4DX 3D") == "4DX"
    assert _premium_label("MS-Infinity Vsn 3d") is None and _premium_label("MS INFVSN 2D") is None
    assert _premium_label("2D") is None


def test_screens_come_from_the_database_until_the_read_is_12_hours_old(sender):
    from fastapi.testclient import TestClient
    from sqlmodel import Session
    from app import db
    from app.main import app
    from app.models import TheatreRead
    from app.sources import set_adapters

    pages = []

    def handler(req):
        if req.url.path.endswith("/regions"):
            return httpx.Response(200, json={"BookMyShow": {"TopCities": [
                {"RegionCode": "HYD", "RegionName": "Hyderabad", "RegionSlug": "hyderabad"}]}})
        pages.append(req.url.path)
        return httpx.Response(200, text=venue_day_page(True))

    a = _adapter(handler)
    set_adapters({"bookmyshow": a})
    with TestClient(app) as c:
        c.post("/api/auth/register", json={"name": "Asha", "email": "asha@example.com", "password": "popcorn-2026"})
        url = "/api/sources/bookmyshow/watch-options?city=HYD&venues=ACAS"
        first = c.get(url).json()
        read = len(pages)
        assert read >= 1 and [s["name"] for s in first["screens"]][:1] == ["SCREEN 1"]
        a._first_pages.clear()                     # a restart: nothing cached in memory
        again = c.get(url).json()
        assert len(pages) == read                  # answered from the database, no request
        assert again["screens"] == first["screens"] and again["languages"] == first["languages"]
        with Session(db.engine) as s:              # 12 hours later the theatre is read again
            row = s.get(TheatreRead, ("bookmyshow", "ACAS"))
            row.read_at -= timedelta(hours=13)
            s.add(row)
            s.commit()
        c.get(url)
        assert len(pages) > read
    set_adapters({})


def test_stored_only_answers_from_the_database_without_any_request(sender):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.sources import set_adapters

    pages = []

    def handler(req):
        if req.url.path.endswith("/regions"):
            return httpx.Response(200, json={"BookMyShow": {"TopCities": [
                {"RegionCode": "HYD", "RegionName": "Hyderabad", "RegionSlug": "hyderabad"}]}})
        pages.append(req.url.path)
        return httpx.Response(200, text=venue_day_page(True))

    set_adapters({"bookmyshow": _adapter(handler)})
    with TestClient(app) as c:
        c.post("/api/auth/register", json={"name": "Asha", "email": "asha@example.com", "password": "popcorn-2026"})
        url = "/api/sources/bookmyshow/watch-options?city=HYD&venues=ACAS"
        empty = c.get(url + "&stored_only=true").json()
        assert empty == {"languages": [], "screens": [], "complete": False} and pages == []
        live = c.get(url).json()                               # the live read stores them
        read = len(pages)
        quick = c.get(url + "&stored_only=true").json()
        assert len(pages) == read                              # no request to the site
        assert quick["screens"] == live["screens"] and quick["complete"] is True
        assert "Telugu" in quick["languages"]
    set_adapters({})
