"""District (district.in, by Zomato) adapter.

Everything comes from ordinary public pages that district.in serves to anyone and
that its robots.txt allows. URLs with query strings are disallowed there, so this
adapter never sends one.

* Cities: the sitemap District publishes for search engines,
    https://cdn.district.in/sitemap/sitemap-cinema-city.xml  (~780 cities)
* Theatres in a city:  /movies/cinemas-in-<city>
* Movies in a city:    /movies/<city>-movie-tickets
* Shows:               /movies/<movie>-movie-tickets-in-<city>-MV<id>
  The page embeds its data as JSON (__NEXT_DATA__): the list of bookable dates and,
  for the FIRST bookable date in the city's default language, every cinema with
  its sessions (time, screen format, language, seats left).

Coverage limit: other dates and languages are only reachable through query-string
URLs, which robots.txt disallows. So District alerts cover "bookings opened" and
new shows on the first open date in the default language, not every date.
"""

from __future__ import annotations

import html
import json
import re
import time
from datetime import datetime
from typing import Any, Optional

import httpx

from ..timeutil import IST
from .base import (
    BOOKABLE,
    COMING_SOON,
    NOT_LISTED,
    City,
    Movie,
    Show,
    ShowSnapshot,
    SourceError,
    Throttle,
    Venue,
    WatchSpec,
)

BASE_URL = "https://www.district.in"
CITY_SITEMAP = "https://cdn.district.in/sitemap/sitemap-cinema-city.xml"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# Shown first in the city picker (District's own "Popular cities" plus big ones).
POPULAR = [
    "new-delhi", "mumbai", "bengaluru", "hyderabad", "chennai", "kolkata", "pune",
    "ahmedabad", "chandigarh", "goa", "jaipur", "lucknow", "kochi", "vizag", "vijayawada",
    "tirupati", "coimbatore", "indore",
]
CITY_NAMES = {"new-delhi": "Delhi / NCR", "vizag": "Vizag (Visakhapatnam)", "bengaluru": "Bengaluru"}

CITIES_TTL = 24 * 3600
VENUES_TTL = 6 * 3600
MOVIES_TTL = 15 * 60
CINEMA_TTL = 90  # theatre pages: shared by watches, re-read at most every 90 s
MAX_THEATRE_PAGES = 5  # the movie list refreshes at least this often

_CARD_RE = re.compile(
    r'<a href="(?:https://www\.district\.in)?/movies/([a-z0-9-]+)-CD(\d+)"[^>]*>(.*?)</a>', re.S
)
_SPAN_RE = re.compile(r"<span[^>]*>(.*?)</span>", re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_NEXT_DATA_RE = re.compile(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', re.S)


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "movie"


def city_name(slug: str) -> str:
    return CITY_NAMES.get(slug) or slug.replace("-", " ").title()


def _text(fragment: str) -> str:
    return " ".join(html.unescape(_TAG_RE.sub(" ", fragment)).split())


# --------------------------------------------------------------------------- parsing


def parse_city_sitemap(xml: str) -> list[City]:
    slugs = sorted({m for m in re.findall(r"/movies/cinemas-in-([a-z0-9-]+)\s*</loc>", xml)})
    popular = [s for s in POPULAR if s in slugs]
    rest = sorted((s for s in slugs if s not in popular), key=city_name)
    return [City(s, city_name(s), True) for s in popular] + [City(s, city_name(s)) for s in rest]


def parse_cinemas_page(page: str) -> list[Venue]:
    venues: dict[str, Venue] = {}
    for slug, cid, inner in _CARD_RE.findall(page):
        if cid in venues:
            continue
        spans = [_text(s) for s in _SPAN_RE.findall(inner)]
        spans = [s for s in spans if s and not s.endswith("km away")]
        name = spans[0] if spans else slug.replace("-", " ").title()
        details = spans[-1] if len(spans) > 1 else None
        venues[cid] = Venue(id=cid, name=name, details=details, url=f"{BASE_URL}/movies/{slug}-CD{cid}")
    return sorted(venues.values(), key=lambda v: v.name.lower())


def parse_city_movies(page: str, city: str) -> list[Movie]:
    movies: dict[str, Movie] = {}
    pattern = re.compile(rf"/movies/([a-z0-9-]+?)-movie-tickets(?:-in-{re.escape(city)})?-MV(\d+)")
    for slug, mid in pattern.findall(page):
        key = f"MV{mid}"
        if key not in movies:
            movies[key] = Movie(
                id=key, name=slug.replace("-", " ").title(), status="listed",
                url=f"{BASE_URL}/movies/{slug}-movie-tickets-in-{city}-MV{mid}",
            )
    return sorted(movies.values(), key=lambda m: m.name)


def parse_movie_rails(page: str, status: str) -> list[Movie]:
    """Movies embedded in a District listing page (proper titles, languages, release dates)."""
    m = _NEXT_DATA_RE.search(page)
    if not m:
        return []
    try:
        rails = json.loads(m.group(1))["props"]["pageProps"]["data"]["serverState"]["EDSResponse"]["rails"]
    except (ValueError, KeyError, TypeError):
        return []
    out: dict[str, Movie] = {}
    for rail in rails or []:
        for item in rail.get("items") or []:
            md = (item.get("ItemDetails") or {}).get("MovieData") or {}
            mid = re.search(r"MV(\d+)", md.get("web_url") or "")
            if not mid or not md.get("name"):
                continue
            key = f"MV{mid.group(1)}"
            released = None
            try:
                released = datetime.fromtimestamp(int(md.get("release_date")), IST).date()
            except (TypeError, ValueError, OverflowError, OSError):
                pass
            langs = tuple(l for l in (md.get("languages") or []) if isinstance(l, str))
            out.setdefault(key, Movie(id=key, name=md["name"].strip(), status=status, languages=langs,
                                      url=md.get("web_url"), release_date=released,
                                      censor=md.get("censor") or None))
    return list(out.values())


def parse_cinema_page(page: str, cinema_id: str) -> tuple[set, set[str]]:
    """(dates on sale at this theatre, content ids of movies playing there now)."""
    m = _NEXT_DATA_RE.search(page)
    if not m:
        return set(), set()
    try:
        state = json.loads(m.group(1))["props"]["pageProps"]["data"]["serverState"]
    except (ValueError, KeyError, TypeError):
        return set(), set()
    c = state.get(str(cinema_id)) or (next(iter(state.values()), {}) if isinstance(state, dict) else {})
    dates = set()
    for d in ((c.get("data") or {}).get("sessionDates")) or []:
        try:
            dates.add(datetime.strptime(str(d)[:10], "%Y-%m-%d").date())
        except ValueError:
            pass
    meta = c.get("meta") or {}
    movies = {str(x.get("contentId")) for x in (meta.get("movies") or []) + (meta.get("groupedMovies") or [])
              if x.get("contentId")}
    return dates, movies


def _availability(s: dict[str, Any]) -> Optional[str]:
    avail, total = s.get("avail"), s.get("total")
    if isinstance(avail, int) and avail <= 0:
        return "sold out"
    status = (s.get("seatStatus") or "").strip().lower()
    if status:
        return status
    if isinstance(avail, int) and isinstance(total, int) and total:
        return "filling fast" if avail / total < 0.25 else "available"
    return None


def parse_movie_page(page: str, *, movie_id: str, page_url: str) -> ShowSnapshot:
    """Status, name and first-date sessions from a movie-in-city page."""
    m = _NEXT_DATA_RE.search(page)
    if not m:
        raise SourceError("District page had no embedded data (layout changed?)")
    try:
        data = json.loads(m.group(1))["props"]["pageProps"]["data"]["serverState"]
    except (ValueError, KeyError, TypeError) as e:
        raise SourceError("District page data in an unexpected shape") from e

    contents = data.get("movieContents") or {}
    content = next(iter(contents.values()), {}) if isinstance(contents, dict) else {}
    sessions_by_fmt = data.get("movieSessions") or {}
    group = next(iter(sessions_by_fmt.values()), {}) if isinstance(sessions_by_fmt, dict) else {}

    meta_movie = (group.get("meta") or {}).get("movie") or {}
    name = meta_movie.get("name") or content.get("name") or ""
    dates = ((group.get("data") or {}).get("sessionDates")) or []

    shows: list[Show] = []
    for bucket in ("nearbyCinemas", "farCinemas"):
        for cinema in ((group.get("pageData") or {}).get(bucket)) or []:
            info = cinema.get("cinemaInfo") or {}
            cid = str(cinema.get("id") or info.get("id") or "")
            cname = info.get("name") or cinema.get("name") or cid
            for s in cinema.get("sessions") or []:
                raw = s.get("showTimeLocal") or ""
                try:
                    when = datetime.fromisoformat(raw[:19])
                except ValueError:
                    continue
                shows.append(Show(
                    venue_id=cid, venue_name=cname, movie_id=movie_id, movie_name=name or movie_id,
                    show_datetime=when, format=(s.get("scrnFmt") or "2D").strip(),
                    language=s.get("lang"), booking_url=page_url, availability=_availability(s),
                    screen=s.get("audi"),
                ))

    if not name and not shows and not dates:
        return ShowSnapshot(NOT_LISTED, movie_id, None, page_url, [])
    open_dates = set()
    for d in dates:
        try:
            open_dates.add(datetime.strptime(str(d)[:10], "%Y-%m-%d").date())
        except ValueError:
            pass
    open_dates |= {s.show_datetime.date() for s in shows}
    status = BOOKABLE if open_dates else COMING_SOON
    return ShowSnapshot(status, movie_id, name or None, page_url, shows, sorted(open_dates))


# --------------------------------------------------------------------------- adapter


class DistrictAdapter:
    name = "district"
    label = "District"

    def __init__(self, min_interval: float = 4.0, client: httpx.AsyncClient | None = None):
        self.throttle = Throttle(min_interval)
        self.client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(25.0, connect=10.0),
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT, "Accept-Language": "en-IN,en;q=0.9"},
        )
        self._cities: tuple[float, list[City]] | None = None
        self._venues: dict[str, tuple[float, list[Venue]]] = {}
        self._movies: dict[str, tuple[float, list[Movie]]] = {}
        self._cinemas: dict[str, tuple[float, tuple[set, set[str]]]] = {}

    async def _get(self, url: str) -> tuple[int, str]:
        if "?" in url:
            raise ValueError("District's robots.txt disallows URLs with query strings")
        async with self.throttle:
            try:
                r = await self.client.get(url, headers={"Accept": "text/html,application/xml"})
            except httpx.HTTPError as e:
                raise SourceError(f"network error: {e.__class__.__name__}: {e}") from e
        if r.status_code in (403, 429, 503):
            retry = r.headers.get("retry-after")
            raise SourceError(f"District refused the request (HTTP {r.status_code})",
                              status_code=r.status_code, blocked=True,
                              retry_after=float(retry) if retry and retry.isdigit() else None)
        if r.status_code >= 500:
            raise SourceError(f"HTTP {r.status_code} from District", status_code=r.status_code)
        return r.status_code, r.text

    async def list_cities(self) -> list[City]:
        if self._cities and time.monotonic() - self._cities[0] < CITIES_TTL:
            return self._cities[1]
        status, xml = await self._get(CITY_SITEMAP)
        cities = parse_city_sitemap(xml) if status == 200 else []
        if not cities:
            raise SourceError(f"District's city list is unavailable (HTTP {status})")
        self._cities = (time.monotonic(), cities)
        return cities

    async def list_venues(self, city_code: str) -> list[Venue]:
        cached = self._venues.get(city_code)
        if cached and time.monotonic() - cached[0] < VENUES_TTL:
            return cached[1]
        status, page = await self._get(f"{BASE_URL}/movies/cinemas-in-{slugify(city_code)}")
        if status == 404:
            return []
        venues = parse_cinemas_page(page)
        self._venues[city_code] = (time.monotonic(), venues)
        return venues

    async def list_movies(self, city_code: str, max_age: float = MOVIES_TTL) -> tuple[float, list[Movie]]:
        """Everything District lists for the city: in theatres (incl. advance booking) and
        coming soon. Cached; returns (fetched_at wall-clock epoch, movies)."""
        city = slugify(city_code)
        cached = self._movies.get(city)
        if cached and time.time() - cached[0] < max_age:
            return cached
        status, page = await self._get(f"{BASE_URL}/movies/{city}-movie-tickets")
        showing = [] if status == 404 else (parse_movie_rails(page, BOOKABLE) or parse_city_movies(page, city))
        upcoming: list[Movie] = []
        status, page = await self._get(f"{BASE_URL}/movies/upcoming-movies-in-{city}")
        if status != 404:
            upcoming = parse_movie_rails(page, COMING_SOON)
        seen = {m.id for m in showing}
        movies = showing + [m for m in upcoming if m.id not in seen]
        entry = (time.time(), movies)
        self._movies[city] = entry
        return entry

    async def search_movies(self, city_code: str, query: str) -> list[Movie]:
        _, movies = await self.list_movies(city_code)
        q = query.lower().strip()
        return [m for m in movies if not q or q in m.name.lower() or q == m.id.lower()]

    async def fetch_shows(self, spec: WatchSpec) -> ShowSnapshot:
        city = slugify(spec.city_code)
        movie_id = spec.movie_id
        m = re.search(r"MV(\d+)", spec.movie_id or spec.movie_query or "")
        if m:
            movie_id = f"MV{m.group(1)}"
        else:
            found = await self.search_movies(city, spec.movie_query)
            if not found:
                return ShowSnapshot(NOT_LISTED)
            movie_id = found[0].id
        slug = slugify(re.sub(r"\(.*?\)", "", spec.movie_query)) if spec.movie_query else "movie"
        url = f"{BASE_URL}/movies/{slug}-movie-tickets-in-{city}-{movie_id}"
        status, page = await self._get(url)
        if status == 404:
            return ShowSnapshot(NOT_LISTED, movie_id, None, url, [])
        snap = parse_movie_page(page, movie_id=movie_id, page_url=url)
        if spec.venue_ids and snap.movie_status == BOOKABLE:
            # District's movie page only has times for the first date. Each watched theatre's
            # own page lists every date on sale there, which shows when your date opens.
            snap.venue_open_dates, snap.venue_likely_dates = {}, {}
            content_id = movie_id.removeprefix("MV")
            # "plays this movie" (confirmed): listed on the theatre page (movies showing today),
            # or the theatre has shows of it on the first open date (covers advance bookings).
            showing_at = {s.venue_id for s in snap.shows}
            first_open = min(snap.open_dates) if snap.open_dates else None
            for vid in spec.venue_ids[:MAX_THEATRE_PAGES]:
                dates, movies = await self._cinema(vid)
                if content_id in movies or vid in showing_at:
                    snap.venue_open_dates[vid] = sorted(dates)
                elif first_open:
                    # The movie page only shows one language version, so a theatre screening
                    # another (Telugu, Hindi…) never appears there. Its dates from the movie's
                    # first open date on are very likely this movie.
                    likely = sorted(d for d in dates if d >= first_open)
                    if likely:
                        snap.venue_likely_dates[vid] = likely
        return snap

    async def _cinema(self, cinema_id: str) -> tuple[set, set[str]]:
        cached = self._cinemas.get(cinema_id)
        if cached and time.monotonic() - cached[0] < CINEMA_TTL:
            return cached[1]
        status, page = await self._get(f"{BASE_URL}/movies/cinema-CD{cinema_id}")
        result = parse_cinema_page(page, cinema_id) if status == 200 else (set(), set())
        self._cinemas[cinema_id] = (time.monotonic(), result)
        return result

    async def aclose(self) -> None:
        await self.client.aclose()
