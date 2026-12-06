"""BookMyShow adapter.

It reads the same JSON the in.bookmyshow.com website loads in your browser
(found by watching the site's own network requests, December 2026):

* Movie status and per-language/per-format event codes:
    GET /api/movies/v1/synopsis/init/dynamic?eventcode=ET...&regionCode=MUMBAI
    - meta.event.bookButton is False and there is no "bookTickets" CTA while a movie is
      "coming soon"; once bookings open, bannerWidget.pageCta[].meta.options lists
      languages -> formats -> eventCode.
* Showtimes for one language and one date, every venue and format:
    GET /api/movies-data/v5/showtimes-by-event/primary-dynamic
        ?etCodes=*&dateCode=YYYYMMDD&language=english&refEventCode=ET...&regionCode=...
    - data.topStickyWidgets holds the bookable dates (dateSelector CTAs)
    - data.showtimeWidgets[type=groupList] -> venueGroup -> venue-card -> showtimesSections
* Movie lists for search: the /explore/movies-<city> and /explore/upcoming-movies-<city>
  HTML pages contain links like /movies/<city>/<slug>/ET00439706.
* Cities: GET /api/explore/v1/discover/regions

The default transport uses browser-compatible TLS/HTTP2. If the site still refuses
a request or serves a challenge, the scheduler backs off and reports the error.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
import time
from datetime import date, datetime
from html import unescape
from typing import Any, Optional
from urllib.parse import urljoin

import httpx

from ..timeutil import now_ist
from ..diff import apply_filters
from .bookmyshow_http import BookMyShowTransport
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

BASE_URL = "https://in.bookmyshow.com"
MAX_DATES_PER_LANGUAGE = 10
CITIES_TTL = 86400
VENUES_TTL = 21600

AVAILABILITY = {"3": "available", "2": "filling fast", "1": "almost full", "0": "sold out"}

FALLBACK_CITIES = [
    City("MUMBAI", "Mumbai"), City("NCR", "Delhi-NCR"), City("BANG", "Bengaluru"),
    City("HYD", "Hyderabad"), City("CHEN", "Chennai"), City("PUNE", "Pune"),
    City("KOLK", "Kolkata"), City("AHD", "Ahmedabad"), City("KOCH", "Kochi"),
    City("CHD", "Chandigarh"),
]
FALLBACK_CITIES = [City(c.code, c.name, popular=True) for c in FALLBACK_CITIES]
FALLBACK_SLUGS = dict(zip(
    [c.code for c in FALLBACK_CITIES],
    ["mumbai", "national-capital-region-ncr", "bengaluru", "hyderabad", "chennai",
     "pune", "kolkata", "ahmedabad", "kochi", "chandigarh"],
))

MOVIE_LINK_RE = re.compile(r"/movies/([a-z0-9-]+)/([a-z0-9-]+)/(ET\d{8})")


# --------------------------------------------------------------------------- parsing
# Pure functions so they can be unit-tested against saved JSON.


def parse_synopsis(data: dict[str, Any]) -> tuple[str, str, dict[str, list[tuple[str, str]]]]:
    """Return (movie name, status, {language: [(format, eventCode), ...]})."""
    event = (data.get("meta") or {}).get("event") or {}
    name = event.get("eventName") or event.get("eventGroupName") or ""
    if not event:
        return name, NOT_LISTED, {}
    ctas = ((data.get("bannerWidget") or {}).get("pageCta")) or []
    book = next(
        (c for c in ctas if c.get("ctaType") == "bookTickets" and c.get("isEnabled", True)), None
    )
    if not event.get("bookButton") or book is None:
        return name, COMING_SOON, {}
    options: dict[str, list[tuple[str, str]]] = {}
    for opt in ((book.get("meta") or {}).get("options")) or []:
        lang = opt.get("language")
        if not lang:
            continue
        fmts = [
            (f.get("dimension", ""), f.get("eventCode", ""))
            for f in opt.get("formats") or []
            if f.get("eventCode") and f.get("eventCode") != "*"
        ]
        if fmts:
            options[lang] = fmts
    return name, BOOKABLE, options


def _date_codes(data: dict[str, Any]) -> list[str]:
    codes: list[str] = []

    def walk(x: Any) -> None:
        if isinstance(x, dict):
            cta = x.get("cta")
            if isinstance(cta, dict) and cta.get("type") == "dateSelector":
                code = (cta.get("additionalData") or {}).get("dateCode")
                if code and code not in codes:
                    codes.append(code)
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(data.get("topStickyWidgets") or [])
    return codes


def parse_showtimes(
    payload: dict[str, Any],
    *,
    movie_id: str,
    movie_name: str,
    language: str,
    format_by_code: dict[str, str],
) -> tuple[Optional[str], list[str], list[Show]]:
    """Return (date served, all bookable dates, shows) for one showtimes response."""
    data = payload.get("data") or {}
    served = (data.get("additionalData") or {}).get("dateCode")
    dates = _date_codes(data)
    shows: list[Show] = []
    for widget in data.get("showtimeWidgets") or []:
        if widget.get("type") != "groupList":
            continue
        for group in widget.get("data") or []:
            for card in group.get("data") or []:
                if card.get("type") != "venue-card":
                    continue
                extra = card.get("additionalData") or {}
                venue_id = extra.get("venueCode") or card.get("id")
                venue_name = extra.get("venueName") or venue_id
                venue_url = _venue_url(card)
                for section in card.get("showtimesSections") or []:
                    code = (section.get("additionalData") or {}).get("eventCode", "")
                    label = _section_label(section)
                    fmt = format_by_code.get(code) or _strip_language(label, language) or "2D"
                    for st in section.get("showtimes") or []:
                        sd = st.get("additionalData") or {}
                        raw = sd.get("showDateTime")
                        if not raw:
                            continue
                        try:
                            when = datetime.strptime(raw, "%Y%m%d%H%M")
                        except ValueError:
                            continue
                        shows.append(
                            Show(
                                venue_id=venue_id,
                                venue_name=venue_name,
                                movie_id=movie_id,
                                movie_name=movie_name,
                                show_datetime=when,
                                format=fmt,
                                language=language,
                                booking_url=venue_url,
                                availability=AVAILABILITY.get(str(sd.get("availStatus"))),
                                screen=None,
                            )
                        )
    return served, dates, shows


def _section_label(section: dict[str, Any]) -> str:
    try:
        return section["text"][0]["components"][0]["text"]
    except (KeyError, IndexError, TypeError):
        return ""


def _strip_language(label: str, language: str) -> str:
    if label.lower().startswith(language.lower()):
        return label[len(language):].strip()
    return label.strip()


def _venue_url(card: dict[str, Any]) -> Optional[str]:
    try:
        for comp in card["header"]["data"]["components"]:
            url = (((comp.get("data") or {}).get("cta") or {}).get("additionalData") or {}).get(
                "redirectionUrl"
            )
            if url:
                return url
    except (KeyError, TypeError):
        pass
    return None


def parse_movie_links(html: str, status: str) -> list[Movie]:
    seen: dict[str, Movie] = {}
    for _city, slug, code in MOVIE_LINK_RE.findall(html):
        if code in seen:
            continue
        seen[code] = Movie(
            id=code,
            name=slug.replace("-", " ").title(),
            status=status,
            url=f"{BASE_URL}/movies/{_city}/{slug}/{code}",
        )
    return list(seen.values())


def _initial_state(page: str) -> dict[str, Any]:
    match = re.search(r"window\.__INITIAL_STATE__\s*=\s*", page)
    if not match:
        return {}
    try:
        state, _ = json.JSONDecoder().raw_decode(page[match.end():])
    except ValueError as exc:
        raise SourceError("BookMyShow returned unreadable page data") from exc
    return state if isinstance(state, dict) else {}


def _queries(state: dict, key: str):
    for query in (state.get(key) or {}).get("queries", {}).values():
        yield query.get("data") or {}


def _walk(value: Any):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk(child)


def parse_movie_page(page: str, status: str) -> list[Movie]:
    """Read listing cards, retaining their actual titles and language metadata."""
    movies: dict[str, Movie] = {}
    for data in _queries(_initial_state(page), "exploreApi"):
        for card in _walk(data.get("listings") or []):
            url = card.get("ctaUrl") or ""
            match = MOVIE_LINK_RE.search(url)
            if not match:
                continue
            lines = ["".join(c.get("text", "") for c in line.get("components", []))
                     for line in card.get("text") or []]
            code = match[3]
            is_movie_card = card.get("styleId") == "listings-movie-card-style"
            languages = (lines[2] if is_movie_card and len(lines) > 2
                         else (card.get("analytics") or {}).get("language", "").title())
            movies.setdefault(code, Movie(
                id=code, name=unescape(lines[0]) if lines else match[2].replace("-", " ").title(),
                status=status, url=urljoin(BASE_URL, url),
                censor=lines[1] if is_movie_card and len(lines) > 1 else None,
                languages=tuple(l.strip() for l in re.split(r"[,|]", languages) if l.strip()),
            ))
    # Some pages only include server-rendered links; also capture cards outside
    # the initial listing (e.g. a spotlight rail), without replacing richer data.
    for movie in parse_movie_links(page, status):
        movies.setdefault(movie.id, movie)
    if not movies and not _initial_state(page):
        raise SourceError("BookMyShow movie page has no readable listing data")
    return list(movies.values())


def parse_venues_page(page: str, city_slug: str) -> list[Venue]:
    venues: dict[str, Venue] = {}
    state = _initial_state(page)
    queries = list(_queries(state, "fetchVenuesListingApi"))
    if not queries:
        raise SourceError("BookMyShow cinema page has no readable theatre data")
    for data in queries:
        if "venues" not in data or data.get("error"):
            raise SourceError("BookMyShow could not load the theatre directory")
        for item in data["venues"] or []:
            code, name = item.get("VenueCode"), item.get("VenueName")
            if not code or not name:
                continue
            slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
            details = [item.get("VenueAddress"), item.get("availableEventFormats", "").replace("|", ", ")]
            venues[code] = Venue(
                code, name, " · ".join(d for d in details if d) or None,
                f"{BASE_URL}/cinemas/{city_slug}/{slug}/buytickets/{code}",
            )
    return sorted(venues.values(), key=lambda v: v.name.lower())


# --------------------------------------------------------------------------- adapter


class BookMyShowAdapter:
    name = "bookmyshow"
    label = "BookMyShow"

    def __init__(self, min_interval: float = 4.0, client: httpx.AsyncClient | None = None,
                 proxy: str | None = None):
        self.throttle = Throttle(min_interval)
        self.proxied = bool((proxy or "").strip())
        self.client = client or httpx.AsyncClient(
            base_url=BASE_URL,
            transport=BookMyShowTransport(proxy=proxy),
            timeout=httpx.Timeout(20.0, connect=10.0),
            follow_redirects=True,
            headers={
                "Accept-Language": "en-IN,en;q=0.9",
                "Referer": BASE_URL + "/",
            },
        )
        # The website generates a random visitor id like this one for every browser.
        self.visitor_id = f"1.{random.randint(10**8, 10**9 - 1)}.{int(time.time() * 1000)}"
        self._cities: list[City] | None = None
        self._cities_at = 0.0
        self._cities_ttl = CITIES_TTL
        self._slugs: dict[str, str] = dict(FALLBACK_SLUGS)
        self._movies: dict[str, tuple[float, list[Movie]]] = {}
        self._venues: dict[str, tuple[float, list[Venue]]] = {}
        self._cities_lock = asyncio.Lock()
        self._movies_lock = asyncio.Lock()
        self._venues_lock = asyncio.Lock()

    # ---- http
    def _api_headers(self, city_code: str) -> dict[str, str]:
        return {
            "Accept": "application/json, text/plain, */*",
            "x-app-code": "WEB",
            "x-platform": "WEB",
            "x-platform-code": "WEB",
            "x-region-code": city_code,
            "x-region-slug": self._slug(city_code),
            "x-bms-id": self.visitor_id,
        }

    async def _get(self, path: str, *, params: dict | None = None, headers: dict | None = None,
                   want_json: bool = True) -> Any:
        async with self.throttle:
            try:
                r = await self.client.get(path, params=params, headers=headers)
            except httpx.HTTPError as e:
                raise SourceError(f"network error: {e.__class__.__name__}: {e}") from e
        ctype = r.headers.get("content-type", "")
        challenge = any(marker in r.text.lower() for marker in
                        ("<title>just a moment", "<title>attention required", "cf-chl-"))
        if r.status_code in (403, 429, 503) or challenge or (want_json and "text/html" in ctype):
            retry = r.headers.get("retry-after")
            hint = ("" if self.proxied or r.status_code != 403 else
                    ". BookMyShow blocks most cloud-server IPs; set BOOKMYSHOW_PROXY_URL on the server")
            raise SourceError(
                f"BookMyShow refused the request (HTTP {r.status_code}"
                f"{', Cloudflare' if 'cloudflare' in r.headers.get('server', '') else ''}"
                f"{', via proxy' if self.proxied else ''}){hint}",
                status_code=r.status_code,
                blocked=True,
                retry_after=float(retry) if retry and retry.isdigit() else None,
            )
        if r.status_code >= 400:
            raise SourceError(f"HTTP {r.status_code} from {path}", status_code=r.status_code)
        if not want_json:
            return r.text
        try:
            return r.json()
        except ValueError as e:
            raise SourceError(f"invalid JSON from {path}") from e

    # ---- cities
    def _slug(self, city_code: str) -> str:
        return self._slugs.get(city_code, city_code.lower())

    async def list_cities(self) -> list[City]:
        async with self._cities_lock:
            if self._cities is not None and time.time() - self._cities_at < self._cities_ttl:
                return self._cities
            try:
                data = await self._get(
                    "/api/explore/v1/discover/regions",
                    headers={"Accept": "application/json, text/plain, */*"},
                )
            except SourceError:
                self._cities = self._cities or FALLBACK_CITIES
                self._cities_at = time.time()
                self._cities_ttl = 300  # don't request a refused directory on every poll
                return self._cities
            root = data.get("BookMyShow") or {}
            cities = []
            for item in (root.get("TopCities") or []) + (root.get("OtherCities") or []):
                code, name = item.get("RegionCode"), item.get("RegionName")
                if code and name:
                    cities.append(City(code, name, item in (root.get("TopCities") or [])))
                    if item.get("RegionSlug"):
                        self._slugs[code] = item["RegionSlug"]
            if not cities:
                raise SourceError("BookMyShow returned no cities")
            self._cities = list({c.code: c for c in cities}.values())
            self._cities_at = time.time()
            self._cities_ttl = CITIES_TTL
        return self._cities

    async def _ensure_slugs(self) -> None:
        await self.list_cities()

    # ---- movies
    async def search_movies(self, city_code: str, query: str) -> list[Movie]:
        _, movies = await self.list_movies(city_code)
        q = query.lower().strip()
        return [m for m in movies if not q or q in m.name.lower() or q == m.id.lower()]

    async def list_movies(self, city_code: str, max_age: float = 900) -> tuple[float, list[Movie]]:
        async with self._movies_lock:
            cached = self._movies.get(city_code)
            if cached and time.time() - cached[0] < max_age:
                return cached
            entry = time.time(), await self._load_movies(city_code)
            self._movies[city_code] = entry
            return entry

    async def _load_movies(self, city_code: str) -> list[Movie]:
        await self._ensure_slugs()
        slug = self._slug(city_code)
        html_headers = {"Accept": "text/html,application/xhtml+xml"}
        movies: dict[str, Movie] = {}
        for path, status in ((f"/explore/movies-{slug}", BOOKABLE),
                             (f"/explore/upcoming-movies-{slug}", COMING_SOON)):
            html = await self._get(path, headers=html_headers, want_json=False)
            for m in parse_movie_page(html, status):
                movies.setdefault(m.id, m)
        return list(movies.values())

    async def list_venues(self, city_code: str) -> list[Venue]:
        async with self._venues_lock:
            cached = self._venues.get(city_code)
            if cached and time.time() - cached[0] < VENUES_TTL:
                return cached[1]
            await self._ensure_slugs()
            slug = self._slug(city_code)
            page = await self._get(f"/{slug}/cinemas", want_json=False,
                                   headers={"Accept": "text/html,application/xhtml+xml"})
            venues = parse_venues_page(page, slug)
            self._venues[city_code] = (time.time(), venues)
            return venues

    async def _resolve_movie_id(self, spec: WatchSpec) -> Optional[str]:
        if spec.movie_id:
            match = re.search(r"ET\d{8}", spec.movie_id, re.I)
            if not match:
                raise SourceError("Use a BookMyShow movie link or ET code for this watch")
            return match.group().upper()
        m = re.search(r"ET\d{8}", spec.movie_query, re.I)
        if m:
            return m.group(0).upper()
        found = await self.search_movies(spec.city_code, spec.movie_query)
        return found[0].id if found else None

    # ---- shows
    async def fetch_shows(self, spec: WatchSpec) -> ShowSnapshot:
        await self._ensure_slugs()
        movie_id = await self._resolve_movie_id(spec)
        if not movie_id:
            return ShowSnapshot(movie_status=NOT_LISTED)

        syn = await self._get(
            "/api/movies/v1/synopsis/init/dynamic",
            params={"eventcode": movie_id, "channel": "web", "isdesktop": "true",
                    "isRnROnly": "false", "regionCode": spec.city_code},
            headers=self._api_headers(spec.city_code),
        )
        name, status, options = parse_synopsis(syn)
        slug = re.sub(r"[^a-z0-9]+", "-", (name or "movie").lower()).strip("-")
        movie_url = f"{BASE_URL}/movies/{self._slug(spec.city_code)}/{slug}/{movie_id}"
        if status != BOOKABLE:
            return ShowSnapshot(status, movie_id, name or spec.movie_query, movie_url, [])
        if not options:
            raise SourceError("BookMyShow booking details contain no language or format options")

        languages = list(options)
        if spec.language:
            languages = [l for l in languages if l.lower() == spec.language.lower()]

        start = max(spec.date_from or now_ist().date(), now_ist().date())
        shows: list[Show] = []
        all_dates: set[str] = set()
        confirmed = False
        for lang in languages:
            fmts = options[lang]
            fmt_by_code = {code: dim for dim, code in fmts}
            ref = fmts[0][1]
            fetched: set[str] = set()
            pending = [start.strftime("%Y%m%d")]
            requests = 0
            while pending and requests < MAX_DATES_PER_LANGUAGE:
                code = pending.pop(0)
                if code in fetched:
                    continue
                payload = await self._get(
                    "/api/movies-data/v5/showtimes-by-event/primary-dynamic",
                    params={"etCodes": "*", "dateCode": code, "isDesktop": "true",
                            "regionCode": spec.city_code, "xLocationShared": "false",
                            "memberId": "", "lsId": "", "subCode": "", "appCode": "WEB",
                            "language": lang.lower(), "refEventCode": ref},
                    headers=self._api_headers(spec.city_code),
                )
                requests += 1
                fetched.add(code)
                served, dates, day_shows = parse_showtimes(
                    payload, movie_id=movie_id, movie_name=name, language=lang,
                    format_by_code=fmt_by_code,
                )
                if served:
                    fetched.add(served)
                shows.extend(day_shows)
                all_dates.update(dates)
                if spec.stop_when_open:
                    unrestricted = not (spec.venue_ids or spec.formats or spec.language)
                    confirmed = bool(apply_filters(day_shows, spec)) or (
                        unrestricted and any(_in_range(d, start, spec.date_to) for d in dates)
                    )
                    if confirmed:
                        break
                pending.extend(
                    d for d in dates
                    if d not in fetched and d not in pending and _in_range(d, start, spec.date_to)
                )
            if confirmed:
                break
        # The API can serve its first open day instead of the requested day.
        # Keep its advertised dates, but never return out-of-range or duplicate shows.
        shows = list({s.key(self.name): s for s in shows
                      if _in_range(s.show_datetime.strftime("%Y%m%d"), start, spec.date_to)}.values())
        open_dates = {datetime.strptime(d, "%Y%m%d").date() for d in all_dates
                      if _in_range(d, None, None)}
        open_dates |= {s.show_datetime.date() for s in shows}
        return ShowSnapshot(BOOKABLE, movie_id, name, movie_url, shows, sorted(open_dates))

    async def aclose(self) -> None:
        await self.client.aclose()


def _in_range(code: str, start: Optional[date], end: Optional[date]) -> bool:
    try:
        d = datetime.strptime(code, "%Y%m%d").date()
    except ValueError:
        return False
    return (start is None or d >= start) and (end is None or d <= end)
