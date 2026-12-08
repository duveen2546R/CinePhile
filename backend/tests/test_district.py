"""District adapter, against small made-up pages in the same shape as district.in's."""

import json
from datetime import date, datetime

import httpx
import pytest

from app.sources.base import BOOKABLE, COMING_SOON, NOT_LISTED, SourceError, WatchSpec
from app.sources.district import (
    DistrictAdapter,
    parse_cinemas_page,
    parse_city_movies,
    parse_city_sitemap,
    parse_cinema_day,
    parse_movie_page,
    theatre_screens,
)

SITEMAP = """<?xml version="1.0"?><urlset>
<url><loc>https://www.district.in/movies/cinemas-in-tirupati</loc></url>
<url><loc>https://www.district.in/movies/cinemas-in-adoni</loc></url>
<url><loc>https://www.district.in/movies/cinemas-in-chennai</loc></url>
<url><loc>https://www.district.in/movies/cinemas-in-new-delhi</loc></url>
</urlset>"""

CINEMAS = """<div>
<a href="https://www.district.in/movies/test-screens-main-road-tirupati-CD111" class="x"><div>
  <span class="name">Test Screens, Main Road, Tirupati</span><span>1.5 km away</span>
  <span class="amen">Parking, Dolby Atmos &amp; Recliners</span></div></a>
<a href="https://www.district.in/movies/test-screens-main-road-tirupati-CD111">again</a>
<a href="/movies/another-hall-tirupati-CD222"><span>Another Hall, Tirupati</span></a>
<a href="https://www.district.in/movies/some-movie-movie-tickets-MV5">not a cinema</a>
</div>"""

MOVIES = """
<a href="/movies/dune-part-three-movie-tickets-in-tirupati-MV207332">Dune</a>
<a href="https://www.district.in/movies/avengers-doomsday-movie-tickets-MV176735">Avengers</a>
<a href="/movies/dune-part-three-movie-tickets-in-tirupati-MV207332">dup</a>"""


def session(cid, when, fmt, lang="Telugu", avail=50, total=100):
    return {"cid": cid, "showTimeLocal": when, "scrnFmt": fmt, "lang": lang, "avail": avail,
            "total": total, "seatStatus": "", "audi": "AUDI 1"}


def movie_page(dates, cinemas, name="Dune: Part Three"):
    state = {"props": {"pageProps": {"data": {"serverState": {
        "movieContents": {"207332": {"name": name}},
        "movieSessions": {"abc": {
            "meta": {"movie": {"name": name}},
            "data": {"sessionDates": dates},
            "pageData": {"nearbyCinemas": cinemas[:1], "farCinemas": cinemas[1:]},
        }},
    }}}}}
    return f'<html><script id="__NEXT_DATA__" type="application/json">{json.dumps(state)}</script></html>'


CINEMA_A = {"id": 111, "cinemaInfo": {"name": "Test Screens, Tirupati"},
            "sessions": [session(111, "2026-12-17T10:00:00", "2D"),
                         session(111, "2026-12-17T21:30:00", "IMAX 3D", avail=0)]}
CINEMA_B = {"id": 222, "cinemaInfo": {"name": "Another Hall, Tirupati"},
            "sessions": [session(222, "2026-12-17T13:15:00", "4DX 3D", avail=10)]}


def test_city_sitemap_lists_popular_first():
    cities = parse_city_sitemap(SITEMAP)
    assert [c.code for c in cities] == ["new-delhi", "chennai", "tirupati", "adoni"]
    assert [c.popular for c in cities] == [True, True, True, False]
    assert cities[0].name == "Delhi / NCR" and cities[2].name == "Tirupati"


def test_cinemas_page():
    venues = parse_cinemas_page(CINEMAS)
    assert [(v.id, v.name) for v in venues] == [("222", "Another Hall, Tirupati"),
                                                ("111", "Test Screens, Main Road, Tirupati")]
    assert venues[1].details == "Parking, Dolby Atmos & Recliners"
    assert venues[1].url.endswith("/movies/test-screens-main-road-tirupati-CD111")


def test_city_movies():
    movies = parse_city_movies(MOVIES, "tirupati")
    assert [(m.id, m.name) for m in movies] == [("MV176735", "Avengers Doomsday"),
                                                ("MV207332", "Dune Part Three")]


def test_movie_page_states():
    url = "https://www.district.in/movies/dune-movie-tickets-in-tirupati-MV207332"
    snap = parse_movie_page(movie_page(["2026-12-17"], [CINEMA_A, CINEMA_B]), movie_id="MV207332",
                            page_url=url)
    assert snap.movie_status == BOOKABLE and snap.movie_name == "Dune: Part Three"
    assert [(s.venue_id, s.format, s.show_datetime) for s in snap.shows] == [
        ("111", "2D", datetime(2026, 12, 17, 10, 0)),
        ("111", "IMAX 3D", datetime(2026, 12, 17, 21, 30)),
        ("222", "4DX 3D", datetime(2026, 12, 17, 13, 15)),
    ]
    assert snap.shows[1].availability == "sold out" and snap.shows[2].availability == "filling fast"
    assert all(s.booking_url == url and s.language == "Telugu" for s in snap.shows)

    soon = parse_movie_page(movie_page([], []), movie_id="MV207332", page_url=url)
    assert soon.movie_status == COMING_SOON and soon.shows == []

    with pytest.raises(SourceError):
        parse_movie_page("<html>no data</html>", movie_id="MV1", page_url=url)


def _adapter(handler):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return DistrictAdapter(min_interval=0, client=client)


async def test_adapter_end_to_end_and_never_uses_query_strings():
    seen = []

    def handler(req: httpx.Request):
        seen.append(str(req.url))
        path = req.url.path
        if path.endswith("sitemap-cinema-city.xml"):
            return httpx.Response(200, text=SITEMAP)
        if path == "/movies/cinemas-in-tirupati":
            return httpx.Response(200, text=CINEMAS)
        if path == "/movies/tirupati-movie-tickets":
            return httpx.Response(200, text=MOVIES)
        if path.endswith("-movie-tickets-in-tirupati-MV207332"):
            return httpx.Response(200, text=movie_page(["2026-12-17"], [CINEMA_A, CINEMA_B]))
        return httpx.Response(404, text="nope")

    a = _adapter(handler)
    assert len(await a.list_cities()) == 4
    assert len(await a.list_venues("tirupati")) == 2
    await a.list_venues("tirupati")  # cached
    assert [m.id for m in await a.search_movies("tirupati", "dune")] == ["MV207332"]

    spec = WatchSpec(city_code="tirupati", movie_query="Dune: Part Three", movie_id="MV207332")
    snap = await a.fetch_shows(spec)
    assert snap.movie_status == BOOKABLE and len(snap.shows) == 3
    by_name = await a.fetch_shows(WatchSpec(city_code="tirupati", movie_query="dune"))
    assert by_name.movie_id == "MV207332"
    gone = await a.fetch_shows(WatchSpec(city_code="tirupati", movie_query="nothing", movie_id="MV9"))
    assert gone.movie_status == NOT_LISTED

    assert sum("cinemas-in-tirupati" in u for u in seen) == 1
    assert not any("?" in u for u in seen)
    await a.aclose()


async def test_refusal_is_reported_as_blocked():
    a = _adapter(lambda req: httpx.Response(429, headers={"retry-after": "120"}))
    with pytest.raises(SourceError) as ei:
        await a.list_venues("tirupati")
    assert ei.value.blocked and ei.value.retry_after == 120
    await a.aclose()


def rails_page(rail_title, movies):
    items = [{"ItemDetails": {"MovieData": {"name": n, "web_url": f"https://www.district.in/movies/x-movie-tickets-MV{i}",
                                            "languages": langs, "release_date": str(ts), "censor": "UA",
                                            "image": f"https://cdn.district.in/movies-assets/images/cinema/p{i}.jpg"}}}
             for n, i, langs, ts in movies]
    state = {"props": {"pageProps": {"data": {"serverState": {"EDSResponse": {"rails": [
        {"title": "In the Spotlight", "items": items[:1]}, {"title": rail_title, "items": items},
        {"title": "Not movies", "items": [{"ItemDetails": {"Other": {}}}]}]}}}}}}
    return f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(state)}</script>'


def test_movie_rails_give_real_titles_languages_and_dates():
    from app.sources.district import parse_movie_rails
    page = rails_page("All movies", [("Avengers: Doomsday", 176735, ["English", "Tamil"], 1797465600),
                                     ("Dune: Part Three", 207332, ["English"], 1796342400)])
    movies = parse_movie_rails(page, BOOKABLE)
    assert [(m.id, m.name, m.languages) for m in movies] == [
        ("MV176735", "Avengers: Doomsday", ("English", "Tamil")), ("MV207332", "Dune: Part Three", ("English",))]
    assert str(movies[0].release_date) == "2026-12-17" and movies[0].status == BOOKABLE
    assert movies[0].poster == "https://cdn.district.in/movies-assets/images/cinema/p176735.jpg"


async def test_list_movies_merges_coming_soon_and_caches():
    calls = []

    def handler(req):
        calls.append(req.url.path)
        if req.url.path == "/movies/tirupati-movie-tickets":
            return httpx.Response(200, text=rails_page("All movies", [("Dune: Part Three", 207332, ["Telugu"], 1796342400)]))
        if req.url.path == "/movies/upcoming-movies-in-tirupati":
            return httpx.Response(200, text=rails_page("Upcoming movies", [("Dune: Part Three", 207332, [], 1), ("Arikomban", 5, ["Tamil"], 1798000000)]))
        return httpx.Response(404)

    a = _adapter(handler)
    _, movies = await a.list_movies("tirupati")
    assert [(m.name, m.status) for m in movies] == [("Dune: Part Three", BOOKABLE), ("Arikomban", COMING_SOON)]
    await a.list_movies("tirupati")
    assert len(calls) == 2  # cached
    await a.list_movies("tirupati", max_age=0)
    assert len(calls) == 4  # forced refresh
    await a.aclose()


def cinema_page(cid, dates, content_ids):
    state = {"props": {"pageProps": {"data": {"serverState": {str(cid): {
        "meta": {"movies": [{"contentId": c, "name": "x"} for c in content_ids]},
        "data": {"sessionDates": dates}}}}}}}
    return f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(state)}</script>'


async def test_theatre_watch_reads_the_theatres_own_dates():
    seen = []

    def handler(req):
        seen.append(req.url.path)
        if req.url.path.endswith("-movie-tickets-in-tirupati-MV207332"):
            return httpx.Response(200, text=movie_page(["2026-12-17"], [CINEMA_A, CINEMA_B]))
        if req.url.path == "/movies/cinema-CD111":
            return httpx.Response(200, text=cinema_page(111, ["2026-12-17", "2026-12-18"], [207332]))
        if req.url.path == "/movies/cinema-CD333":
            return httpx.Response(200, text=cinema_page(333, ["2026-12-17"], [999]))
        if req.url.path == "/movies/cinema-CD222":
            return httpx.Response(200, text=cinema_page(222, ["2026-12-17", "2026-12-18"], [999]))
        return httpx.Response(404)

    a = _adapter(handler)
    spec = WatchSpec(city_code="tirupati", movie_query="Dune", movie_id="MV207332", venue_ids=["111", "222"])
    snap = await a.fetch_shows(spec)
    # 111 lists the movie; 222 doesn't list it, but has shows of it on the first date
    assert set(snap.venue_open_dates) == {"111", "222"}
    only_listed = await a.fetch_shows(WatchSpec(city_code="tirupati", movie_query="Dune", movie_id="MV207332",
                                                venue_ids=["333"]))
    assert only_listed.venue_open_dates == {}  # neither listed nor showing it
    await a.fetch_shows(spec)
    assert seen.count("/movies/cinema-CD111") == 1  # cached between checks
    no_filter = await a.fetch_shows(WatchSpec(city_code="tirupati", movie_query="Dune", movie_id="MV207332"))
    assert no_filter.venue_open_dates is None
    await a.aclose()


async def test_unlisted_theatre_dates_from_first_open_date_are_likely():
    def handler(req):
        if req.url.path.endswith("-movie-tickets-in-tirupati-MV207332"):
            return httpx.Response(200, text=movie_page(["2026-12-17"], [CINEMA_A]))
        if req.url.path == "/movies/cinema-CD444":  # shows another movie today; opened 17-18 Dec
            return httpx.Response(200, text=cinema_page(444, ["2026-12-05", "2026-12-17", "2026-12-18"], [999]))
        return httpx.Response(404)

    a = _adapter(handler)
    snap = await a.fetch_shows(WatchSpec(city_code="tirupati", movie_query="Dune", movie_id="MV207332",
                                         venue_ids=["444"]))
    assert snap.venue_open_dates == {}
    assert {k: [str(d) for d in v] for k, v in snap.venue_likely_dates.items()} == {"444": ["2026-12-17", "2026-12-18"]}
    await a.aclose()


def dated_cinema_page(cid, dates, sessions, movies):
    state = {str(cid): {
        "meta": {"cinema": {"name": "Big Screens, Chennai"},
                 "groupedMovies": [{"contentId": int(m), "name": n} for m, n in movies.items()]},
        "data": {"sessionDates": dates},
        "arrangedSessions": [{"sessions": sessions}],
    }}
    data = {"props": {"pageProps": {"data": {"serverState": state}}}}
    return f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>'


def dsession(content, when, fmt, lang, audi):
    return {"contentId": content, "showTimeLocal": when, "scrnFmt": fmt, "lang": lang, "audi": audi,
            "avail": 40, "total": 100}


DAY_SESSIONS = [
    {**dsession(207332, "2026-12-20T19:45:00", "IMAX 2D", "English", "AUDI 5"),
     "premium": 1, "premiumLabel": "BigPix"},
    dsession(207332, "2026-12-20T13:00:00", "2D", "Tamil", "AUDI  2"),
    dsession(176276, "2026-12-20T10:00:00", "3D", "Tamil", "AUDI 7"),
]


def test_dated_theatre_page_gives_screen_format_and_language():
    page = dated_cinema_page(333, ["2026-12-06", "2026-12-20"], DAY_SESSIONS,
                             {"207332": "Dune: Part Three", "176276": "Ramayana"})
    dates, shows = parse_cinema_day(page, "333", booking_url="https://x/cinema-CD333")
    assert date(2026, 12, 20) in dates
    assert [(s.movie_id, s.screen, s.format, s.language) for s in shows] == [
        ("MV207332", "AUDI 5", "IMAX 2D", "English"),
        ("MV207332", "AUDI 2", "2D", "Tamil"),
        ("MV176276", "AUDI 7", "3D", "Tamil"),
    ]
    assert shows[0].screen_label == "BIGPIX" and shows[1].screen_label is None
    assert theatre_screens(shows) == [{"name": "AUDI 2", "label": None, "formats": ["2D"]},
                                      {"name": "AUDI 5", "label": "BIGPIX", "formats": ["IMAX 2D"]},
                                      {"name": "AUDI 7", "label": None, "formats": ["3D"]}]


@pytest.mark.parametrize(("language", "screens", "opened"), [
    ("English", ["333:AUDI 5"], True),
    ("English", [], True),
    ("English", ["333:AUDI 2"], False),
    ("Hindi", [], False),
    ("Tamil", ["333:AUDI 2"], True),
])
async def test_date_watch_reads_the_dated_theatre_page(language, screens, opened):
    from app.diff import bookings_confirmed, detect
    seen = []

    def handler(req: httpx.Request):
        seen.append(str(req.url))
        if req.url.path.endswith("-movie-tickets-in-chennai-MV207332"):
            return httpx.Response(200, text=movie_page([], []))  # movie page: nothing yet
        if req.url.path == "/movies/cinema-CD333" and req.url.params.get("fromdate") == "2026-12-20":
            return httpx.Response(200, text=dated_cinema_page(
                333, ["2026-12-06", "2026-12-20"], DAY_SESSIONS, {"207332": "Dune: Part Three"}))
        return httpx.Response(404, text="nope")

    a = _adapter(handler)
    day = date(2026, 12, 20)
    spec = WatchSpec(city_code="chennai", movie_query="Dune: Part Three", movie_id="MV207332",
                     venue_ids=["333"], language=language, screens=screens, date_from=day, date_to=day,
                     watch_id=1)
    shared = await a.fetch_shows(spec)
    assert shared.all_movies                          # every movie at the theatre that day
    snap = a.narrow_snapshot(shared, spec)
    assert {s.movie_id for s in snap.shows} == {"MV207332"}
    _, _, status = detect("district", spec, None, snap)
    assert bookings_confirmed(spec, status) is opened
    # every screen on the page is reported for storing, not just this movie's
    assert [x["name"] for x in shared.venue_screens["333"][1]] == ["AUDI 2", "AUDI 5", "AUDI 7"]
    # the dated theatre page is the only request: the movie page isn't needed any more
    assert seen == ["https://www.district.in/movies/cinema-CD333?fromdate=2026-12-20"]
    await a.aclose()


async def test_screen_list_reads_the_next_open_dates_too():
    """A screen with no show on the theatre's first open date must still be offered."""
    asked = []
    dates = ["2026-12-20", "2026-12-21", "2026-12-22"]

    def handler(req):
        asked.append(str(req.url).split("cinema-CD333", 1)[1])
        day = req.url.params.get("fromdate") or "2026-12-20"
        audi = {"2026-12-20": "AUDI 1", "2026-12-21": "AUDI 4", "2026-12-22": "AUDI 9"}[day]
        return httpx.Response(200, text=dated_cinema_page(
            333, dates, [dsession(207332, f"{day}T19:45:00", "2D", "Tamil", audi)], {"207332": "Dune"}))

    a = _adapter(handler)
    screens, _, _ = await a.theatre_options("333")
    assert [s["name"] for s in screens] == ["AUDI 1", "AUDI 4", "AUDI 9"]
    assert asked == ["", "?fromdate=2026-12-21", "?fromdate=2026-12-22"]
    await a.aclose()
