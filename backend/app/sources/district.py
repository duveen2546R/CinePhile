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

* One theatre on one date:  /movies/cinema-CD<id>?fromdate=YYYY-MM-DD
  Every session at that theatre that day, for every movie and language, with its
  screen ("AUDI 5"), screen format and language.

District's robots.txt disallows URLs with query strings. The owner of this app chose
to read the dated theatre page anyway (one request per watched theatre per check),
because it is the only page that shows screens and languages for dates after the
first. Nothing else uses a query string, and _get only sends one when asked to.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import random
import time
import uuid
from dataclasses import dataclass, field, replace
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

log = logging.getLogger("cinephile.district")

# Pages a person is waiting on in the watch form (lists, screens, languages) use their own,
# shorter gap, so they never queue behind the background watch checks' 4-second gap.
BROWSE_INTERVAL = 1.0

CITIES_TTL = 24 * 3600
VENUES_TTL = 6 * 3600
MOVIES_TTL = 15 * 60
CINEMA_TTL = 10  # theatre pages: shared by watches, re-read at most every 10 s (each check)
MAX_THEATRE_PAGES = 5  # new watches have one theatre (schemas.DISTRICT_MAX_THEATRES); older ones up to 5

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
            poster = md.get("image")
            out.setdefault(key, Movie(id=key, name=md["name"].strip(), status=status, languages=langs,
                                      url=md.get("web_url"), release_date=released,
                                      censor=md.get("censor") or None,
                                      poster=poster if isinstance(poster, str) and poster.startswith("https://") else None))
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


def _cinema_state(page: str, cinema_id: str) -> dict:
    m = _NEXT_DATA_RE.search(page)
    if not m:
        return {}
    try:
        state = json.loads(m.group(1))["props"]["pageProps"]["data"]["serverState"]
    except (ValueError, KeyError, TypeError):
        return {}
    if not isinstance(state, dict):
        return {}
    return state.get(str(cinema_id)) or next(iter(state.values()), {}) or {}


def _cinema_sessions(c: dict) -> list[dict]:
    out = [s for a in (c.get("arrangedSessions") or []) for s in (a.get("sessions") or [])]
    return out or list(((c.get("pageData") or {}).get("sessions")) or [])


def parse_cinema_day(page: str, cinema_id: str, *, booking_url: str) -> tuple[set, list[Show]]:
    """(dates on sale at the theatre, every session shown on the page) from a theatre page.
    Show.movie_id is the District content id prefixed with MV, like the movie pages."""
    c = _cinema_state(page, cinema_id)
    meta = c.get("meta") or {}
    cname = (meta.get("cinema") or {}).get("name") or str(cinema_id)
    names = {str(x.get("contentId")): x.get("name") for x in (meta.get("groupedMovies") or []) + (meta.get("movies") or [])
             if x.get("contentId")}
    dates = set()
    for d in ((c.get("data") or {}).get("sessionDates")) or []:
        try:
            dates.add(datetime.strptime(str(d)[:10], "%Y-%m-%d").date())
        except ValueError:
            pass
    shows: list[Show] = []
    for s in _cinema_sessions(c):
        try:
            when = datetime.fromisoformat((s.get("showTimeLocal") or "")[:19])
        except ValueError:
            continue
        content = str(s.get("contentId") or "")
        if not content:
            continue
        shows.append(Show(
            venue_id=str(cinema_id), venue_name=cname, movie_id=f"MV{content}",
            movie_name=names.get(content) or f"MV{content}", show_datetime=when,
            format=(s.get("scrnFmt") or "2D").strip(), language=s.get("lang") or s.get("languageLabel"),
            booking_url=booking_url, availability=_availability(s),
            screen=" ".join((s.get("audi") or "").split()) or None,
            screen_label=_premium_label(s),
        ))
    return dates, shows


# --------------------------------------------------------------------------- shows & seats


@dataclass(frozen=True)
class SeatArea:
    """A seat class of one show, e.g. ELITE: 424 of 449 free."""

    code: str
    label: str
    avail: int
    total: int
    price: Optional[float] = None


@dataclass(frozen=True)
class ShowSession:
    """One exact show: movie + theatre + screen + time. Everything the seat map needs."""

    session_id: str          # District's sid, e.g. "42236"
    cinema_id: str
    provider_id: str         # pid
    movie_code: str          # mid, e.g. "OBDX1Z"
    format_id: str           # fid / mcd, used in the seat-layout URL
    content_id: str          # 168832 -> movie_id "MV168832"
    movie_name: str
    venue_name: str
    show_datetime: datetime
    screen: Optional[str]
    screen_label: Optional[str]
    format: str
    language: Optional[str]
    enc_session_id: Optional[str] = None
    areas: tuple[SeatArea, ...] = ()
    avail: Optional[int] = None
    total: Optional[int] = None

    @property
    def movie_id(self) -> str:
        return f"MV{self.content_id}"

    def booking_url(self) -> str:
        """District's own seat page for this show (where people book)."""
        if not self.enc_session_id:
            return f"{BASE_URL}/movies/cinema-CD{self.cinema_id}"
        return (f"{BASE_URL}/movies/seat-layout/{self.format_id}?encsessionid={self.enc_session_id}"
                f"&fromdate={self.show_datetime.date().isoformat()}&freeseating=false&fromsessions=true"
                f"&type=CINEMAS&contentid={self.content_id}")


@dataclass(frozen=True)
class SeatRow:
    """One row of one seat class: how many seats are free right now."""

    area: str      # seat class code, e.g. "EL"
    area_label: str
    row: str       # row letter as printed in the hall, e.g. "A"
    free: int
    total: int

    @property
    def taken(self) -> int:
        return self.total - self.free


def parse_cinema_sessions(page: str, cinema_id: str) -> list[ShowSession]:
    """Every show on a (dated) theatre page, with its seat classes and the ids the
    seat map needs."""
    c = _cinema_state(page, cinema_id)
    meta = c.get("meta") or {}
    cname = (meta.get("cinema") or {}).get("name") or str(cinema_id)
    names = {str(x.get("contentId")): x.get("name") for x in (meta.get("groupedMovies") or []) + (meta.get("movies") or [])
             if x.get("contentId")}
    out: list[ShowSession] = []
    for s in _cinema_sessions(c):
        try:
            when = datetime.fromisoformat((s.get("showTimeLocal") or "")[:19])
        except ValueError:
            continue
        sid, content = str(s.get("sid") or ""), str(s.get("contentId") or "")
        if not sid or not content:
            continue
        areas = []
        for a in s.get("areas") or []:
            try:
                areas.append(SeatArea(code=str(a.get("code") or a.get("label") or "?"),
                                      label=str(a.get("label") or a.get("code") or "Seats"),
                                      avail=int(a.get("sAvail") or 0), total=int(a.get("sTotal") or 0),
                                      price=float(a["price"]) if a.get("price") is not None else None))
            except (TypeError, ValueError):
                continue
        out.append(ShowSession(
            session_id=sid, cinema_id=str(s.get("cid") or cinema_id), provider_id=str(s.get("pid") or ""),
            movie_code=str(s.get("mid") or ""), format_id=str(s.get("fid") or s.get("mcd") or ""),
            content_id=content, movie_name=names.get(content) or f"MV{content}", venue_name=cname,
            show_datetime=when, screen=" ".join((s.get("audi") or "").split()) or None,
            screen_label=_premium_label(s), format=(s.get("scrnFmt") or "2D").strip(),
            language=s.get("lang") or s.get("languageLabel"), enc_session_id=s.get("encSessionId"),
            areas=tuple(areas),
            avail=s.get("avail") if isinstance(s.get("avail"), int) else None,
            total=s.get("total") if isinstance(s.get("total"), int) else None,
        ))
    return out


def parse_seat_layout(data: dict) -> list[SeatRow]:
    """Rows of a show's seat map (District's select-seat answer). A seat is free when its
    SeatStatus is "0"; anything else (sold, held back, blocked) is taken."""
    rows: list[SeatRow] = []
    areas = ((data.get("seatLayout") or {}).get("colAreas") or {}).get("objArea") or []
    for area in areas:
        code = str(area.get("AreaCode") or area.get("AreaDesc") or "?")
        label = str(area.get("AreaDesc") or code)
        for r in area.get("objRow") or []:
            seats = [x for x in (r.get("objSeat") or []) if isinstance(x, dict)]
            if not seats:
                continue
            name = str(r.get("PhyRowId") or r.get("GridRowId") or "?").strip()
            free = sum(1 for x in seats if str(x.get("SeatStatus")) == "0")
            rows.append(SeatRow(area=code, area_label=label, row=name, free=free, total=len(seats)))
    return rows


def _premium_label(s: dict[str, Any]) -> Optional[str]:
    """District's name for a premium screen ("BIGPIX", "INSIGNIA", "IMAX"), if any."""
    label = " ".join(str(s.get("premiumLabel") or "").split())
    return label.upper() or None


def theatre_screens(shows: list[Show]) -> list[dict]:
    """[{name: "SCREEN 1", label: "BIGPIX", formats: ["2D", ...]}, ...] seen in a theatre's
    sessions. label is None for an ordinary screen."""
    found: dict[str, set[str]] = {}
    labels: dict[str, str] = {}
    for s in shows:
        if s.screen:
            name = " ".join(s.screen.upper().split())
            found.setdefault(name, set()).add(s.format)
            if s.screen_label:
                labels.setdefault(name, s.screen_label)

    def order(name: str):
        num = re.search(r"\d+", name)
        return (int(num.group()) if num else 10_000, name)
    return [{"name": n, "label": labels.get(n), "formats": sorted(found[n])} for n in sorted(found, key=order)]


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
                    screen=s.get("audi"), screen_label=_premium_label(s),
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
        self.throttle = Throttle(min_interval)  # background watch checks
        self.browse_throttle = Throttle(min(BROWSE_INTERVAL, min_interval))  # someone is waiting
        self._locks: dict[str, asyncio.Lock] = {}
        self._refreshing: set[str] = set()
        self._tasks: set[asyncio.Task] = set()
        self.client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(25.0, connect=10.0),
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT, "Accept-Language": "en-IN,en;q=0.9"},
        )
        self._cities: tuple[float, list[City]] | None = None
        self._venues: dict[str, tuple[float, list[Venue]]] = {}
        self._movies: dict[str, tuple[float, list[Movie]]] = {}
        self._cinemas: dict[str, tuple[float, tuple[set, set[str]]]] = {}
        self._cinema_days: dict[tuple[str, str], tuple[float, tuple[set, list[Show]]]] = {}
        self._day_sessions: dict[tuple[str, str], list[ShowSession]] = {}
        self._guest_token = (f"{int(time.time() * 1000)}_{random.randint(10**17, 10**18 - 1)}_"
                             f"{''.join(random.choices('abcdefghijklmnopqrstuvwxyz0123456789', k=10))}")
        self._first_pages: dict[str, tuple[float, tuple[set, list[Show]]]] = {}

    async def _get(self, url: str, *, dated_theatre_page: bool = False,
                   browse: bool = False) -> tuple[int, str]:
        if "?" in url and not dated_theatre_page:
            raise ValueError("only the dated theatre page may use a query string")
        async with (self.browse_throttle if browse else self.throttle):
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

    # ---- lists for the watch form: cached, served stale while refreshing, one download
    #      per key even when several people ask at once.

    def _lock(self, key: str) -> asyncio.Lock:
        return self._locks.setdefault(key, asyncio.Lock())

    def _refresh_later(self, key: str, load) -> None:
        """Refresh an expired list in the background; the caller gets the cached copy now."""
        if key in self._refreshing:
            return
        self._refreshing.add(key)

        async def run():
            try:
                async with self._lock(key):
                    await load()
            except Exception as e:  # noqa: BLE001 - the stale copy stays in use
                log.info("background refresh of %s failed: %s", key, e)
            finally:
                self._refreshing.discard(key)

        task = asyncio.get_running_loop().create_task(run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def list_cities(self) -> list[City]:
        if self._cities and time.monotonic() - self._cities[0] < CITIES_TTL:
            return self._cities[1]
        if self._cities:
            self._refresh_later("cities", self._load_cities)
            return self._cities[1]
        async with self._lock("cities"):
            return self._cities[1] if self._cities else await self._load_cities()

    async def _load_cities(self) -> list[City]:
        status, xml = await self._get(CITY_SITEMAP, browse=True)
        cities = parse_city_sitemap(xml) if status == 200 else []
        if not cities:
            raise SourceError(f"District's city list is unavailable (HTTP {status})")
        self._cities = (time.monotonic(), cities)
        return cities

    async def list_venues(self, city_code: str) -> list[Venue]:
        cached = self._venues.get(city_code)
        if cached and time.monotonic() - cached[0] < VENUES_TTL:
            return cached[1]
        key = f"venues:{city_code}"
        if cached:
            self._refresh_later(key, lambda: self._load_venues(city_code))
            return cached[1]
        async with self._lock(key):
            cached = self._venues.get(city_code)
            return cached[1] if cached else await self._load_venues(city_code)

    async def _load_venues(self, city_code: str) -> list[Venue]:
        status, page = await self._get(f"{BASE_URL}/movies/cinemas-in-{slugify(city_code)}", browse=True)
        venues = [] if status == 404 else parse_cinemas_page(page)
        self._venues[city_code] = (time.monotonic(), venues)
        return venues

    async def list_movies(self, city_code: str, max_age: float = MOVIES_TTL) -> tuple[float, list[Movie]]:
        """Everything District lists for the city: in theatres (incl. advance booking) and
        coming soon. Cached; returns (fetched_at wall-clock epoch, movies). An expired list is
        returned at once and refreshed in the background; max_age=0 forces a fresh download."""
        city = slugify(city_code)
        cached = self._movies.get(city)
        if cached and time.time() - cached[0] < max_age:
            return cached
        key = f"movies:{city}"
        if cached and max_age > 0:
            self._refresh_later(key, lambda: self._load_movies(city))
            return cached
        async with self._lock(key):
            cached = self._movies.get(city)
            if cached and max_age > 0 and time.time() - cached[0] < max_age:
                return cached
            return await self._load_movies(city)

    async def _load_movies(self, city: str) -> tuple[float, list[Movie]]:
        # Both pages at once (still spaced by the browse gap).
        (s1, showing_page), (s2, upcoming_page) = await asyncio.gather(
            self._get(f"{BASE_URL}/movies/{city}-movie-tickets", browse=True),
            self._get(f"{BASE_URL}/movies/upcoming-movies-in-{city}", browse=True),
        )
        showing = [] if s1 == 404 else (parse_movie_rails(showing_page, BOOKABLE)
                                        or parse_city_movies(showing_page, city))
        upcoming = [] if s2 == 404 else parse_movie_rails(upcoming_page, COMING_SOON)
        seen = {m.id for m in showing}
        movies = showing + [m for m in upcoming if m.id not in seen]
        entry = (time.time(), movies)
        self._movies[city] = entry
        return entry

    async def search_movies(self, city_code: str, query: str) -> list[Movie]:
        _, movies = await self.list_movies(city_code)
        q = query.lower().strip()
        return [m for m in movies if not q or q in m.name.lower() or q == m.id.lower()]

    @staticmethod
    def _theatre_day(spec: WatchSpec) -> bool:
        """A watch for one date at chosen theatres: the theatre's dated page answers it alone."""
        return bool(spec.venue_ids and spec.date_from and spec.date_to in (None, spec.date_from))

    @staticmethod
    def _movie_id(spec: WatchSpec) -> Optional[str]:
        m = re.search(r"MV(\d+)", spec.movie_id or spec.movie_query or "")
        return f"MV{m.group(1)}" if m else None

    def fetch_key(self, spec: WatchSpec) -> tuple:
        """What fetch_shows reads. A theatre + date watch reads only that theatre's page for the
        date, which lists every movie, so all movies there share one check. Other watches read
        the movie's page too. Language, screens and formats are applied per watch afterwards."""
        if self._theatre_day(spec):
            return (slugify(spec.city_code), "theatre-day", spec.date_from, tuple(sorted(spec.venue_ids)))
        movie = self._movie_id(spec) or spec.movie_query.strip().lower()
        return (slugify(spec.city_code), movie, spec.date_from, spec.date_to,
                tuple(sorted(spec.venue_ids)))

    async def fetch_shows(self, spec: WatchSpec) -> ShowSnapshot:
        if self._theatre_day(spec) and self._movie_id(spec):
            return await self._theatre_day_snapshot(spec)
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

    async def _theatre_day_snapshot(self, spec: WatchSpec) -> ShowSnapshot:
        """Every show of every movie at the watched theatres on the watched date: one request
        per theatre, shared by all watches there. narrow_snapshot cuts it down per watch."""
        day = spec.date_from
        shows: list[Show] = []
        dates_at: dict[str, list] = {}
        screens: dict[str, tuple[str, list[dict]]] = {}
        for vid in spec.venue_ids[:MAX_THEATRE_PAGES]:
            dates, sessions = await self.cinema_day(vid, day)
            dates_at[vid] = sorted(dates | {day})
            if sessions:
                screens[vid] = (sessions[0].venue_name, theatre_screens(sessions))
            shows += [sh for sh in sessions if sh.show_datetime.date() == day]
        return ShowSnapshot(BOOKABLE, shows=shows, venue_open_dates=dates_at,
                            venue_screens=screens or None, all_movies=True)

    def narrow_snapshot(self, snap: ShowSnapshot, spec: WatchSpec) -> ShowSnapshot:
        """One watch's view of a shared theatre + date snapshot: only its movie's shows."""
        if not snap.all_movies:
            return snap
        movie_id = self._movie_id(spec) or (spec.movie_id or "")
        city = slugify(spec.city_code)
        slug = slugify(re.sub(r"\(.*?\)", "", spec.movie_query)) if spec.movie_query else "movie"
        url = f"{BASE_URL}/movies/{slug}-movie-tickets-in-{city}-{movie_id}"
        mine = [replace(sh, booking_url=url) for sh in snap.shows if sh.movie_id == movie_id]
        at = {sh.venue_id for sh in mine}
        name = next((sh.movie_name for sh in mine if sh.movie_name and sh.movie_name != movie_id), None)
        return ShowSnapshot(
            BOOKABLE if mine else COMING_SOON, movie_id, name, url, mine,
            sorted({sh.show_datetime.date() for sh in mine}),
            venue_open_dates={v: ds for v, ds in (snap.venue_open_dates or {}).items() if v in at},
            venue_screens=snap.venue_screens,
        )

    async def cinema_day(self, cinema_id: str, day) -> tuple[set, list[Show]]:
        """Dates on sale at a theatre and every session there on `day` (all movies)."""
        key = (str(cinema_id), day.isoformat())
        cached = self._cinema_days.get(key)
        if cached and time.monotonic() - cached[0] < CINEMA_TTL:
            return cached[1]
        page_url = f"{BASE_URL}/movies/cinema-CD{cinema_id}"
        status, page = await self._get(f"{page_url}?fromdate={day.isoformat()}", dated_theatre_page=True)
        result = (parse_cinema_day(page, cinema_id, booking_url=page_url) if status == 200 else (set(), []))
        self._day_sessions[key] = parse_cinema_sessions(page, cinema_id) if status == 200 else []
        self._cinema_days[key] = (time.monotonic(), result)
        return result

    async def cinema_sessions(self, cinema_id: str, day) -> list[ShowSession]:
        """Every show at a theatre on `day`, with seat classes. Shares the 10 s theatre-page
        cache with the watch checks, so it costs nothing extra when they run."""
        await self.cinema_day(cinema_id, day)
        return self._day_sessions.get((str(cinema_id), day.isoformat()), [])

    async def seat_map(self, show: ShowSession) -> list[SeatRow]:
        """Row-by-row seats of one show, from District's booking service (select-seat).

        Each call opens a short-lived checkout session on District's side, so callers must
        keep this rare: the seat-alert checker only calls it when seat counts jump, and caps
        calls per show and per hour (see app/seats.py)."""
        url = (f"{BASE_URL}/gw/consumer/movies/v1/select-seat"
               "?version=3&site_id=1&channel=mweb&child_site_id=1&platform=district")
        body = {"cinemaId": int(show.cinema_id), "sessionId": show.session_id,
                "providerId": int(show.provider_id) if show.provider_id.isdigit() else show.provider_id,
                "screenOnTop": True, "freeSeating": "false", "screenFormat": show.format,
                "moviecode": show.movie_code, "config": {"socialDistancing": 1}, "retrieve": False,
                "contentId": show.content_id}
        headers = {"Accept": "application/json", "Content-Type": "application/json; charset=utf-8",
                   "api_source": "district", "paytmcinemaid": str(show.cinema_id), "x-app-type": "ed_mweb",
                   "x-guest-token": self._guest_token, "x-request-id": str(uuid.uuid4()),
                   "x-trace-id": str(uuid.uuid4()), "Origin": BASE_URL, "Referer": show.booking_url()}
        async with self.throttle:
            try:
                r = await self.client.post(url, json=body, headers=headers)
            except httpx.HTTPError as e:
                raise SourceError(f"network error: {e.__class__.__name__}: {e}") from e
        if r.status_code in (403, 429, 503):
            raise SourceError(f"District refused the seat map (HTTP {r.status_code})",
                              status_code=r.status_code, blocked=True)
        if r.status_code >= 400:
            raise SourceError(f"HTTP {r.status_code} from District's seat map", status_code=r.status_code)
        try:
            rows = parse_seat_layout(r.json())
        except ValueError as e:
            raise SourceError("District's seat map was not JSON") from e
        if not rows:
            raise SourceError("District's seat map had no seats (layout changed?)")
        return rows

    async def theatre_options(self, cinema_id: str) -> tuple[list[dict], list[str], Optional[str]]:
        """(screens, languages, theatre name) at a theatre, from its own page (first open date)."""
        cached = self._first_pages.get(str(cinema_id))
        if cached and time.monotonic() - cached[0] < VENUES_TTL:
            dates, shows = cached[1]
        else:
            page_url = f"{BASE_URL}/movies/cinema-CD{cinema_id}"
            status, page = await self._get(page_url, browse=True)
            dates, shows = parse_cinema_day(page, cinema_id, booking_url=page_url) if status == 200 else (set(), [])
            self._first_pages[str(cinema_id)] = (time.monotonic(), (dates, shows))
        langs = sorted({s.language for s in shows if s.language})
        return theatre_screens(shows), langs, (shows[0].venue_name if shows else None)

    async def movie_languages(self, city_code: str, movie_id: str) -> list[str]:
        """Every language version District lists for a movie in a city."""
        city = slugify(city_code)
        status, page = await self._get(f"{BASE_URL}/movies/movie-movie-tickets-in-{city}-{movie_id}", browse=True)
        if status != 200:
            return []
        m = _NEXT_DATA_RE.search(page)
        try:
            state = json.loads(m.group(1))["props"]["pageProps"]["data"]["serverState"] if m else {}
        except (ValueError, KeyError, TypeError):
            return []
        langs: list[str] = []
        for c in (state.get("movieContents") or {}).values():
            for g in c.get("languageFormatGroups") or []:
                lang = g.get("lang") or g.get("language")
                if lang and lang not in langs:
                    langs.append(lang)
        for g in (state.get("movieSessions") or {}).values() if not langs else ():
            for lang in ((g.get("meta") or {}).get("movie") or {}).get("languages") or []:
                if isinstance(lang, str) and lang not in langs:
                    langs.append(lang)
        return langs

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
