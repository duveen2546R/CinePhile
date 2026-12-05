import json
from datetime import date, datetime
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
        cities = await a.list_cities()
        assert len(cities) >= 2000 and cities[0].popular
        assert len({c.code for c in cities}) == len(cities)
        assert any(c.code == "TIRU" and c.name == "Tirupati" for c in cities)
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


async def test_proxy_is_applied_to_browser_session_without_leaking_credentials(monkeypatch):
    from curl_cffi.requests import RequestsError
    from app.sources import bookmyshow_http

    proxy = "http://test-user:secret-password@proxy.example:7000"
    options = []

    class Session:
        def __init__(self, **kwargs):
            options.append(kwargs)

        async def request(self, *args, **kwargs):
            raise RequestsError(f"Failed to connect to {proxy}")

        async def close(self):
            pass

    monkeypatch.setattr(bookmyshow_http, "AsyncSession", Session)
    async with httpx.AsyncClient(transport=bookmyshow_http.BookMyShowTransport(proxy)) as client:
        with pytest.raises(httpx.RequestError) as error:
            await client.get("https://in.bookmyshow.com/test")
        assert options[0]["proxy"] == proxy
        assert "secret-password" not in str(error.value) and "test-user" not in str(error.value)


@pytest.mark.parametrize("proxy", ["not-a-url", "file:///tmp/test", "http://", "http://proxy.example:bad"])
def test_invalid_proxy_settings_fail_without_echoing_the_url(proxy):
    from app.sources.bookmyshow_http import BookMyShowTransport
    with pytest.raises(ValueError, match="BOOKMYSHOW_PROXY_URL") as error:
        BookMyShowTransport(proxy)
    assert proxy not in str(error.value)


async def test_adapter_proxy_failure_has_actionable_safe_error():
    proxy = "http://test-user:secret-password@proxy.example:7000"

    def failed(request):
        raise httpx.ConnectError(f"Could not connect using {proxy}", request=request)

    client = httpx.AsyncClient(base_url="https://in.bookmyshow.com", transport=httpx.MockTransport(failed))
    adapter = BookMyShowAdapter(min_interval=0, client=client, proxy_url=proxy)
    try:
        with pytest.raises(SourceError) as error:
            await adapter.list_movies("MUMBAI")
        assert "BOOKMYSHOW_PROXY_URL" in str(error.value)
        assert "secret-password" not in str(error.value)
    finally:
        await adapter.aclose()


def test_bookmyshow_watch_sends_filtered_alert_once(fake, sender):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.sources import set_adapters

    released = False

    def handler(req):
        if req.url.path.endswith("/regions"):
            return httpx.Response(200, json={"BookMyShow": {"TopCities": [
                {"RegionCode": "MUMBAI", "RegionName": "Mumbai", "RegionSlug": "mumbai"}]}})
        if req.url.path == "/mumbai/cinemas":
            return httpx.Response(200, text=cinema_page())
        if req.url.path.startswith("/explore/"):
            return httpx.Response(200, text=listing_page())
        if "synopsis" in req.url.path:
            return httpx.Response(200, json=load(
                "bms_synopsis_bookable.json" if released else "bms_synopsis_coming_soon.json"))
        assert req.url.params["dateCode"] == "20261217"
        assert req.url.params["language"] == "english"
        return httpx.Response(200, json=load("bms_showtimes_day1.json"))

    set_adapters({"bookmyshow": _adapter(handler)})
    with TestClient(app) as client:
        assert client.post("/api/auth/register", json={
            "name": "Asha", "email": "asha@example.com", "password": "popcorn-2026",
        }).status_code == 201
        sender.sent.clear()
        assert client.get("/api/sources/bookmyshow/cities").json()[0]["popular"]
        assert len(client.get("/api/sources/bookmyshow/venues?city=MUMBAI").json()) == 2
        assert client.get("/api/sources/bookmyshow/movie-list?city=MUMBAI").json()["movies"][0]["name"] == "Test Movie: Part One"
        response = client.post("/api/watches", json={
            "source": "bookmyshow", "city_code": "MUMBAI", "movie_query": "Test Movie",
            "movie_id": "ET00000001", "venue_ids": ["TSTA"], "formats": ["IMAX"],
            "language": "English", "date_from": "2026-12-17", "date_to": "2026-12-17",
        })
        assert response.status_code == 201
        path = f"/api/watches/{response.json()['id']}/poll"
        baseline = client.post(path).json()
        assert baseline["ok"] and baseline["baseline"] and baseline["new_events"] == []
        released = True
        result = client.post(path).json()
        assert result["ok"] and result["show_count"] == 1
        assert [e["kind"] for e in result["new_events"]] == ["booking_opened", "new_show"]
        assert result["new_events"][1]["format"] == "IMAX 3D"
        assert client.post(path).json()["new_events"] == []
        assert len(sender.sent) == 1
        assert sender.sent[0].to == ["asha@example.com"]
        assert "bookmyshow.com" in sender.sent[0].html
