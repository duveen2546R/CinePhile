import json
from datetime import date
from pathlib import Path

import httpx
import pytest

from app.sources.base import BOOKABLE, COMING_SOON, SourceError, WatchSpec
from app.sources.bookmyshow import BookMyShowAdapter, parse_movie_links, parse_showtimes, parse_synopsis

FIX = Path(__file__).parent / "fixtures"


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


async def test_cloudflare_block_is_reported_not_evaded():
    def handler(req):
        return httpx.Response(403, headers={"server": "cloudflare", "content-type": "text/html"},
                              text="<html>Attention Required</html>")

    a = _adapter(handler)
    with pytest.raises(SourceError) as ei:
        await a.fetch_shows(WatchSpec(city_code="MUMBAI", movie_query="x", movie_id="ET00000001"))
    assert ei.value.blocked and ei.value.status_code == 403
    await a.aclose()
