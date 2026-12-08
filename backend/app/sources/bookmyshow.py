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
* One theatre on one date, every movie (strict watches, December 2026):
    GET /cinemas/<city>/<slug>/buytickets/<venueCode>/<YYYYMMDD>   (HTML; slug is ignored)
    - window.__INITIAL_STATE__.venueShowtimesFunctionalApi.queries["getShowtimesByVenue-…"]
      .data.ShowDatesArray[].DateCode: dates on sale at the theatre
      .data.showDetailsTransformed.Event[].ChildEvents[]: one per language + format, with
      EventCode (ET…), EventGroup (EG…, shared by every version of the movie), EventLanguage,
      EventDimension, and ShowTimes[] (SessionId, ScreenName, AvailStatus, Categories[]).
    - A date that isn't on sale yet serves the theatre's first open date instead, so shows
      are always checked against the requested date.

What BookMyShow offers compared with District (checked live, December 2026):
    theatre + date page with every movie ...... yes  (shared checks, "Just opened" feed)
    screen names ("SCREEN 4") ................. yes  (no premium screen label like BIGPIX)
    language versions of a movie .............. yes  (synopsis booking options)
    movie posters ............................. yes  (listing cards)
    per-show booking link ..................... yes  (/movies/<city>/seat-layout/ET…/venue/session/date)
    seat counts per class ..................... from the seat map (show times only carry a 0-3 level)
    seat map .................................. yes  (anonymous, no booking started; see below)

* Seat map of one show (seat-release alerts), what the seat page loads for any visitor:
    POST https://services-in.bookmyshow.com/doTrans.aspx  (form: strCommand=GETSEATLAYOUT,
    strVenueCode, strParam1=session id, lngTransactionIdentifier=0, i.e. no booking started)
    - BookMyShow.strData is AES-CBC encrypted with the key in the website's own public script
      (zero IV), which every visitor's browser uses to draw the seats. Decrypted it reads
      "<class>:<id>:<code>:…|…||<grid row>:<row letter>:<seat>:<seat>…|…", each seat being
      <class id><status><number>+<seat no>; status 1 = free, 4 = free "best seat", 2 = sold,
      0 = gap.

The default transport uses browser-compatible TLS/HTTP2. If the site still refuses
a request or serves a challenge, the scheduler backs off and reports the error.
"""

from __future__ import annotations

import asyncio
import base64
import json
import random
import re
import time
from dataclasses import dataclass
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
    SCREENS,
    SEAT_ALERTS,
    STRICT_WATCH,
    THEATRE_DAY,
    City,
    ListCache,
    Movie,
    Show,
    ShowSnapshot,
    SourceError,
    Throttle,
    Venue,
    WatchSpec,
    theatre_screens,
)

BASE_URL = "https://in.bookmyshow.com"
MAX_DATES_PER_LANGUAGE = 10
CITIES_TTL = 86400
VENUES_TTL = 21600
MOVIES_TTL = 15 * 60
CINEMA_TTL = 10  # theatre pages: shared by watches, re-read at most every 10 s (each check)
SYNOPSIS_TTL = 15 * 60
BROWSE_INTERVAL = 1.0  # pages someone is waiting on in the watch form
MAX_THEATRE_PAGES = 5
SEAT_SERVICE = "https://services-in.bookmyshow.com/doTrans.aspx"
# The website's own seat-layout key, from its public JavaScript (December 2026). If BookMyShow
# changes it, seat maps stop decoding and seat alerts report an error (ticket watches go on).
SEAT_LAYOUT_KEY = b"kYp3s6v9y$B&E)H+MbQeThWmZq4t7w!z"
FREE_SEATS = {"1", "4"}  # available, available "best seat"
OPTION_DATES = 4  # the watch form's screen list reads the theatre's first few open dates
# Premium formats named in a show's format ("EPIQ 3D"), shown on the screen like District's BIGPIX.
# Only formats that play in their own hall: "MS - Infinity Vision" is a version of the film
# (any screen can show it), so it never labels a screen.
PREMIUM_FORMATS = ("IMAX", "EPIQ", "4DX", "SCREENX", "DOLBY CINEMA", "ICE", "MX4D", "PXL", "ONYX",
                   "INSIGNIA", "HDR BY BARCO")


def _premium_label(fmt: str) -> Optional[str]:
    up = " ".join((fmt or "").upper().replace("-", " ").split())
    for name in PREMIUM_FORMATS:
        if re.search(rf"\b{re.escape(name)}\b", up):
            return name
    return None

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


def _poster(url: Any) -> Optional[str]:
    """A listing card's portrait image without BookMyShow's overlays (likes badge etc.)."""
    if not isinstance(url, str) or not url.startswith("https://"):
        return None
    m = re.match(r"(https://assets-in\.bmscdn\.com/discovery-catalog/events/)tr:[^/]*/(.+)$", url)
    return f"{m[1]}tr:w-400,h-600,bg-CCCCCC/{m[2]}" if m else url


def parse_movie_page(page: str, status: str, groups: Optional[dict[str, str]] = None) -> list[Movie]:
    """Read listing cards, retaining their actual titles and language metadata. `groups`, if
    given, is filled with {ET code: EG group code} from the cards."""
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
            group = card.get("id") if re.fullmatch(r"EG\d+", str(card.get("id") or "")) else None
            if group and groups is not None:
                groups[code] = group
            languages = (lines[2] if is_movie_card and len(lines) > 2
                         else (card.get("analytics") or {}).get("language", "").title())
            movies.setdefault(code, Movie(
                id=code, name=unescape(lines[0]) if lines else match[2].replace("-", " ").title(),
                status=status, url=urljoin(BASE_URL, url),
                censor=lines[1] if is_movie_card and len(lines) > 1 else None,
                languages=tuple(l.strip() for l in re.split(r"[,|]", languages) if l.strip()),
                poster=_poster((card.get("image") or {}).get("url")),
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


def _venue_day_data(page: str) -> dict[str, Any]:
    for key, query in ((_initial_state(page).get("venueShowtimesFunctionalApi") or {})
                       .get("queries") or {}).items():
        if key.startswith("getShowtimesByVenue-"):
            return query.get("data") or {}
    return {}


def _code_date(code: Any) -> Optional[date]:
    try:
        return datetime.strptime(str(code)[:8], "%Y%m%d").date()
    except ValueError:
        return None


def parse_venue_day(data: dict[str, Any], venue_id: str, *, region_slug: str) -> tuple[set[date], list[Show]]:
    """(dates on sale at the theatre, every show on the page) from a theatre's showtimes.

    Show.movie_id is the movie's EG group code, shared by all of its language and format
    versions (each version has its own ET code); see BookMyShowAdapter.movie_key."""
    # Dates BookMyShow greys out (isDisabled) are listed but not on sale yet.
    dates = {d for d in (_code_date(x.get("DateCode")) for x in data.get("ShowDatesArray") or []
                         if not x.get("isDisabled")) if d}
    details = data.get("showDetailsTransformed") or {}
    vname = (details.get("Venues") or {}).get("VenueName") or venue_id
    shows: list[Show] = []
    for event in details.get("Event") or []:
        title = (event.get("EventTitle") or "").strip()
        for child in event.get("ChildEvents") or []:
            code, group = child.get("EventCode") or "", child.get("EventGroup") or event.get("EventGroup") or ""
            if not code:
                continue
            for st in child.get("ShowTimes") or []:
                try:
                    when = datetime.strptime(str(st.get("ShowDateTime")), "%Y%m%d%H%M")
                except ValueError:
                    continue
                session = st.get("SessionId")
                url = (f"{BASE_URL}/movies/{region_slug}/seat-layout/{code}/{venue_id}/{session}/{when:%Y%m%d}"
                       if session else f"{BASE_URL}/cinemas/{region_slug}/theatre/buytickets/{venue_id}/{when:%Y%m%d}")
                shows.append(Show(
                    venue_id=venue_id, venue_name=vname, movie_id=group or code,
                    movie_name=title or child.get("EventName") or code, show_datetime=when,
                    format=(child.get("EventDimension") or "2D").strip(),
                    language=child.get("EventLanguage") or None, booking_url=url,
                    availability=AVAILABILITY.get(str(st.get("AvailStatus"))),
                    screen=" ".join(str(st.get("ScreenName") or "").upper().split()) or None,
                    screen_label=_premium_label(child.get("EventDimension") or ""),
                ))
    return dates, shows


# --------------------------------------------------------------------------- seats


@dataclass(frozen=True)
class BmsShowSession:
    """One exact BookMyShow show: movie version + theatre + screen + time (seat alerts)."""

    session_id: str
    cinema_id: str
    event_code: str          # this language/format version, ET…
    content_id: str          # the movie's group, EG… (what seat_movie_key returns)
    movie_name: str
    venue_name: str
    show_datetime: datetime
    screen: Optional[str]
    format: str
    language: Optional[str]
    region: str
    areas: tuple = ()        # district.SeatArea, counts unknown until the seat map is read
    screen_label: Optional[str] = None
    avail: Optional[int] = None
    total: Optional[int] = None
    show_seat_no: str = "Y"
    best_seats: str = "N"
    couple_seats: str = "N"

    @property
    def movie_id(self) -> str:
        return self.event_code

    def booking_url(self) -> str:
        """BookMyShow's own seat page for this show."""
        return (f"{BASE_URL}/movies/{self.region}/seat-layout/{self.event_code}/{self.cinema_id}/"
                f"{self.session_id}/{self.show_datetime:%Y%m%d}")


def parse_venue_sessions(data: dict[str, Any], venue_id: str, *, region_slug: str) -> list[BmsShowSession]:
    """Every show on a theatre's page with its seat classes (price and availability level)."""
    from .district import SeatArea
    details = data.get("showDetailsTransformed") or {}
    venue = details.get("Venues") or {}
    vname = venue.get("VenueName") or venue_id
    out: list[BmsShowSession] = []
    for event in details.get("Event") or []:
        title = (event.get("EventTitle") or "").strip()
        for child in event.get("ChildEvents") or []:
            code = child.get("EventCode") or ""
            for st in child.get("ShowTimes") or []:
                try:
                    when = datetime.strptime(str(st.get("ShowDateTime")), "%Y%m%d%H%M")
                except ValueError:
                    continue
                if not code or not st.get("SessionId"):
                    continue
                areas = []
                for c in st.get("Categories") or []:
                    try:
                        price = float(c["CurPrice"]) if c.get("CurPrice") else None
                    except (TypeError, ValueError):
                        price = None
                    areas.append(SeatArea(code=str(c.get("AreaCatCode") or c.get("PriceCode") or "?"),
                                          label=str(c.get("PriceDesc") or "Seats").strip(), avail=None,
                                          total=None, price=price,
                                          availability=AVAILABILITY.get(str(c.get("AvailStatus")))))
                out.append(BmsShowSession(
                    session_id=str(st["SessionId"]), cinema_id=venue_id, event_code=code,
                    content_id=child.get("EventGroup") or event.get("EventGroup") or code,
                    movie_name=title or child.get("EventName") or code, venue_name=vname, show_datetime=when,
                    screen=" ".join(str(st.get("ScreenName") or "").upper().split()) or None,
                    format=(child.get("EventDimension") or "2D").strip(),
                    language=child.get("EventLanguage") or None, region=region_slug, areas=tuple(areas),
                    screen_label=_premium_label(child.get("EventDimension") or ""),
                    show_seat_no=str(venue.get("ShowSeatNo") or "Y"),
                    best_seats=str(venue.get("BestSeatsAvail") or "N"),
                    couple_seats=str(venue.get("CoupleSeats") or st.get("CoupleSeats") or "N"),
                ))
    return out


def decrypt_seat_layout(str_data: str) -> str:
    """BookMyShow's seat string, decrypted the way its seat page does it in the browser."""
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    try:
        raw = base64.b64decode(str_data)
        d = Cipher(algorithms.AES(SEAT_LAYOUT_KEY), modes.CBC(bytes(16))).decryptor()
        out = d.update(raw) + d.finalize()
    except (ValueError, TypeError) as e:
        raise SourceError("BookMyShow's seat map couldn't be decoded (its format changed?)") from e
    if out and 0 < out[-1] <= 16 and out.endswith(bytes([out[-1]]) * out[-1]):
        out = out[:-out[-1]]  # PKCS#7 padding
    text = out.decode("utf-8", "replace")
    if "||" not in text:
        raise SourceError("BookMyShow's seat map couldn't be decoded (its format changed?)")
    return text


def parse_seat_layout_string(text: str) -> list:
    """Rows of a decrypted seat string, as district.SeatRow (free and total seats per row and
    seat class). Gaps (status 0) are not seats; 1 and 4 are free; anything else is taken."""
    from .district import SeatRow
    head, _, body = text.partition("||")
    areas: dict[str, tuple[str, str]] = {}
    for part in head.split("|"):
        bits = part.split(":")
        if len(bits) >= 3 and bits[1]:
            areas[bits[1]] = (bits[2] or bits[1], bits[0].strip() or bits[2])
    rows: list = []
    for line in body.split("|"):
        bits = line.split(":")
        if len(bits) < 3:
            continue
        name = bits[1].strip()
        counts: dict[str, list[int]] = {}
        for seat in bits[2:]:
            token = seat.split("+")[0]
            if len(token) < 2 or token[1] == "0":
                continue
            c = counts.setdefault(token[0], [0, 0])
            c[1] += 1
            if token[1] in FREE_SEATS:
                c[0] += 1
        if not name or name == "-":
            continue
        for area_id, (free, total) in counts.items():
            code, label = areas.get(area_id, (area_id, area_id))
            rows.append(SeatRow(area=code, area_label=label, row=name, free=free, total=total))
    return rows


# --------------------------------------------------------------------------- adapter


class BookMyShowAdapter(ListCache):
    name = "bookmyshow"
    label = "BookMyShow"
    capabilities = frozenset({STRICT_WATCH, SCREENS, THEATRE_DAY, SEAT_ALERTS})
    # Show times carry no seat counts: the seat checker takes them from the seat map, which is
    # read on its own timer (settings.bms_seat_map_*), not only when counts jump.
    counts_from_map = True

    def __init__(self, min_interval: float = 4.0, client: httpx.AsyncClient | None = None,
                 proxy: str | None = None):
        self.throttle = Throttle(min_interval)  # background watch checks
        self.browse_throttle = Throttle(min(BROWSE_INTERVAL, min_interval))  # someone is waiting
        self._init_list_cache()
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
        self._groups: dict[str, str] = {}  # ET code -> EG group code (every version of a movie)
        self._synopses: dict[tuple[str, str], tuple[float, tuple]] = {}
        self._cinema_days: dict[tuple[str, str], tuple[float, tuple[set, list[Show]]]] = {}
        self._first_pages: dict[str, tuple[float, tuple[set, list[Show]]]] = {}
        self._day_sessions: dict[tuple[str, str], list[BmsShowSession]] = {}
        self._venue_city: dict[str, str] = {}  # theatre -> city code (its page URL needs it)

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
                   want_json: bool = True, browse: bool = False) -> Any:
        async with (self.browse_throttle if browse else self.throttle):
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
                    headers={"Accept": "application/json, text/plain, */*"}, browse=True,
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

    async def list_movies(self, city_code: str, max_age: float = MOVIES_TTL) -> tuple[float, list[Movie]]:
        """Cached; an expired list is returned at once and refreshed in the background;
        max_age=0 forces a fresh download."""
        cached = self._movies.get(city_code)
        if cached and time.time() - cached[0] < max_age:
            return cached
        key = f"movies:{city_code}"
        if cached and max_age > 0:
            self._refresh_later(key, lambda: self._load_movies(city_code))
            return cached
        async with self._lock(key):
            cached = self._movies.get(city_code)
            if cached and max_age > 0 and time.time() - cached[0] < max_age:
                return cached
            return await self._load_movies(city_code)

    async def _load_movies(self, city_code: str) -> tuple[float, list[Movie]]:
        await self._ensure_slugs()
        slug = self._slug(city_code)
        html_headers = {"Accept": "text/html,application/xhtml+xml"}
        movies: dict[str, Movie] = {}
        for path, status in ((f"/explore/movies-{slug}", BOOKABLE),
                             (f"/explore/upcoming-movies-{slug}", COMING_SOON)):
            html = await self._get(path, headers=html_headers, want_json=False, browse=True)
            for m in parse_movie_page(html, status, self._groups):
                movies.setdefault(m.id, m)
        entry = (time.time(), list(movies.values()))
        self._movies[city_code] = entry
        return entry

    async def list_venues(self, city_code: str) -> list[Venue]:
        cached = self._venues.get(city_code)
        if cached and time.time() - cached[0] < VENUES_TTL:
            return cached[1]
        key = f"venues:{city_code}"
        if cached:
            self._refresh_later(key, lambda: self._load_venues(city_code))
            return cached[1]
        async with self._lock(key):
            cached = self._venues.get(city_code)
            return cached[1] if cached else await self._load_venues(city_code)

    async def _load_venues(self, city_code: str) -> list[Venue]:
        await self._ensure_slugs()
        slug = self._slug(city_code)
        page = await self._get(f"/{slug}/cinemas", want_json=False, browse=True,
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

    # ---- one theatre on one date (strict watches)
    @staticmethod
    def _theatre_day(spec: WatchSpec) -> bool:
        """A strict watch (the same rule as schemas.is_strict_watch): a movie, one theatre, one
        date, no format names. A BookMyShow watch made before strict watches (several theatres,
        a range, an open-ended date or formats) keeps the movie-wide check."""
        return bool((spec.movie_id or "").strip() and len(spec.venue_ids) == 1 and spec.date_from
                    and spec.date_to == spec.date_from and not spec.formats)

    def fetch_key(self, spec: WatchSpec) -> tuple:
        """What fetch_shows reads. A theatre + date watch reads only that theatre's page for the
        date, which lists every movie, so all movies there share one check (same shape as
        District's key, which scheduler.theatre_day_of recognises)."""
        if self._theatre_day(spec):
            return (spec.city_code, "theatre-day", spec.date_from, tuple(sorted(spec.venue_ids)))
        from .base import default_fetch_key
        return default_fetch_key(spec)

    async def _venue_page(self, city_code: str, venue_id: str, day: date, *,
                          browse: bool = False) -> tuple[set, list[Show]]:
        """The theatre's page for `day`. The URL needs the theatre's city (404 otherwise)."""
        await self._ensure_slugs()
        region = self._slug(city_code)
        page = await self._get(f"/cinemas/{region}/{self._venue_slug(city_code, venue_id)}/buytickets/{venue_id}/{day:%Y%m%d}",
                               want_json=False, browse=browse,
                               headers={"Accept": "text/html,application/xhtml+xml"})
        data = _venue_day_data(page)
        if not data and not _initial_state(page):
            raise SourceError("BookMyShow theatre page has no readable showtimes (layout changed?)")
        dates, shows = parse_venue_day(data, venue_id, region_slug=region)
        self._learn_groups(data)
        self._venue_city[str(venue_id)] = city_code
        self._day_sessions[(str(venue_id), day.isoformat())] = [
            x for x in parse_venue_sessions(data, venue_id, region_slug=region) if x.show_datetime.date() == day]
        return dates, shows

    def _venue_slug(self, city_code: str, venue_id: str) -> str:
        """The theatre's name in its page URL. BookMyShow ignores it, except that some words
        ("cinema") are routes of their own, so an unknown theatre gets a neutral one."""
        for v in (self._venues.get(city_code) or (0, []))[1]:
            if v.id == venue_id:
                return re.sub(r"[^a-z0-9]+", "-", v.name.lower()).strip("-") or "theatre"
        return "theatre"

    def _learn_groups(self, data: dict) -> None:
        for event in ((data.get("showDetailsTransformed") or {}).get("Event")) or []:
            for child in event.get("ChildEvents") or []:
                if child.get("EventCode") and child.get("EventGroup"):
                    self._groups.setdefault(child["EventCode"], child["EventGroup"])

    async def cinema_day(self, city_code: str, venue_id: str, day: date) -> tuple[set, list[Show]]:
        """Dates on sale at a theatre and every show there on `day` (all movies). Cached
        10 s, so watches of different movies at this theatre and date share one read."""
        key = (str(venue_id), day.isoformat())
        cached = self._cinema_days.get(key)
        if cached and time.monotonic() - cached[0] < CINEMA_TTL:
            return cached[1]
        dates, shows = await self._venue_page(city_code, venue_id, day)
        # A date that isn't open yet serves the theatre's first open date instead.
        result = (dates, [sh for sh in shows if sh.show_datetime.date() == day])
        self._cinema_days[key] = (time.monotonic(), result)
        return result

    async def _theatre_day_snapshot(self, spec: WatchSpec) -> ShowSnapshot:
        """Every show of every movie at the watched theatres on the watched date: one request
        per theatre, shared by all watches there. narrow_snapshot cuts it down per watch."""
        day = spec.date_from
        shows: list[Show] = []
        dates_at: dict[str, list] = {}
        screens: dict[str, tuple[str, list[dict]]] = {}
        for vid in spec.venue_ids[:MAX_THEATRE_PAGES]:
            dates, sessions = await self.cinema_day(spec.city_code, vid, day)
            dates_at[vid] = sorted(dates | ({day} if sessions else set()))
            if sessions:
                screens[vid] = (sessions[0].venue_name, theatre_screens(sessions))
            shows += sessions
        return ShowSnapshot(BOOKABLE, shows=shows, venue_open_dates=dates_at,
                            venue_screens=screens or None, all_movies=True)

    async def cinema_sessions(self, venue_id: str, day: date, city: Optional[str] = None) -> list[BmsShowSession]:
        """Every show at a theatre on `day`, with seat classes. Shares the 10 s theatre-page
        cache with the ticket checks, so it costs nothing extra when they run."""
        city = city or self._venue_city.get(str(venue_id))
        if not city:
            raise SourceError("BookMyShow needs the theatre's city to read its page")
        await self.cinema_day(city, venue_id, day)
        return self._day_sessions.get((str(venue_id), day.isoformat()), [])

    async def seat_movie_key(self, city_code: str, movie_id: str) -> Optional[str]:
        """The id shows are grouped under (EG…) for a picked movie (ET…)."""
        code = (movie_id or "").strip().upper()
        if not re.fullmatch(r"ET\d{8}", code):
            return None
        return await self._group_of(WatchSpec(city_code, "", movie_id=code))

    async def seat_map(self, show: BmsShowSession) -> list:
        """Row-by-row seats of one show: the seat page's own request, with no booking started."""
        form = {"strAppCode": "WEB", "lngTransactionIdentifier": "0", "strCommand": "GETSEATLAYOUT",
                "strVenueCode": show.cinema_id, "strParam1": show.session_id, "strParam2": "WEB",
                "strParam3": "", "strParam4": "", "strParam5": show.show_seat_no,
                "strParam6": show.best_seats, "strParam7": show.couple_seats, "strParam8": "",
                "strParam9": "", "strParam10": "", "strFormat": "json"}
        async with self.throttle:
            try:
                r = await self.client.post(SEAT_SERVICE, files={k: (None, v) for k, v in form.items()}, headers={
                    "Accept": "application/json, text/plain, */*", "Origin": BASE_URL, "Referer": show.booking_url()})
            except httpx.HTTPError as e:
                raise SourceError(f"network error: {e.__class__.__name__}: {e}") from e
        if r.status_code in (403, 429, 503):
            raise SourceError(f"BookMyShow refused the seat map (HTTP {r.status_code})",
                              status_code=r.status_code, blocked=True)
        if r.status_code >= 400:
            raise SourceError(f"HTTP {r.status_code} from BookMyShow's seat map", status_code=r.status_code)
        try:
            answer = (r.json() or {}).get("BookMyShow") or {}
        except ValueError as e:
            raise SourceError("BookMyShow's seat map was not JSON") from e
        if str(answer.get("blnSuccess")).lower() != "true" or not answer.get("strData"):
            raise SourceError(f"BookMyShow's seat map is unavailable: {answer.get('strException') or 'no data'}")
        rows = parse_seat_layout_string(decrypt_seat_layout(answer["strData"]))
        if not rows:
            raise SourceError("BookMyShow's seat map had no seats (layout changed?)")
        return rows

    def movie_key(self, movie_id: str) -> str:
        """The id theatre pages list this movie under: its EG group code, once known."""
        code = (movie_id or "").strip().upper()
        return self._groups.get(code, code)

    async def _group_of(self, spec: WatchSpec) -> str:
        code = (spec.movie_id or "").strip().upper()
        if code and code not in self._groups and re.fullmatch(r"ET\d{8}", code):
            try:
                await self._synopsis(spec.city_code, code)
            except SourceError:
                pass  # the ET code itself still matches theatre pages with that version
        return self.movie_key(code)

    async def narrow_snapshot(self, snap: ShowSnapshot, spec: WatchSpec) -> ShowSnapshot:
        """One watch's view of a shared theatre + date snapshot: only its movie's shows."""
        if not snap.all_movies:
            return snap
        code = (spec.movie_id or "").strip().upper()
        group = await self._group_of(spec)
        mine = [sh for sh in snap.shows if sh.movie_id in (group, code)]
        at = {sh.venue_id for sh in mine}
        name = next((sh.movie_name for sh in mine if sh.movie_name), None) or spec.movie_query
        slug = re.sub(r"[^a-z0-9]+", "-", (name or "movie").lower()).strip("-") or "movie"
        url = f"{BASE_URL}/movies/{self._slug(spec.city_code)}/{slug}/{code}"
        return ShowSnapshot(
            BOOKABLE if mine else COMING_SOON, code, name, url, mine,
            sorted({sh.show_datetime.date() for sh in mine}),
            venue_open_dates={v: ds for v, ds in (snap.venue_open_dates or {}).items() if v in at},
            venue_screens=snap.venue_screens,
        )

    async def _synopsis(self, city_code: str, movie_id: str, *, browse: bool = False) -> tuple:
        """(name, status, {language: [(format, ET code)]}) for a movie, cached 15 minutes."""
        key = (city_code, movie_id)
        cached = self._synopses.get(key)
        if cached and time.monotonic() - cached[0] < SYNOPSIS_TTL:
            return cached[1]
        await self._ensure_slugs()
        syn = await self._get(
            "/api/movies/v1/synopsis/init/dynamic",
            params={"eventcode": movie_id, "channel": "web", "isdesktop": "true",
                    "isRnROnly": "false", "regionCode": city_code},
            headers=self._api_headers(city_code), browse=browse,
        )
        result = parse_synopsis(syn)
        group = ((syn.get("meta") or {}).get("event") or {}).get("eventGroupCode")
        if group:
            self._groups[movie_id] = group
            for fmts in result[2].values():
                for _, code in fmts:
                    self._groups.setdefault(code, group)
        self._synopses[key] = (time.monotonic(), result)
        return result

    async def theatre_options(self, venue_id: str, city: Optional[str] = None) -> tuple[list[dict], list[str], Optional[str]]:
        """(screens, languages, theatre name) at a theatre, from its pages for its first few open
        dates: a screen (an EPIQ hall, say) may have no show today but several tomorrow."""
        cached = self._first_pages.get(str(venue_id))
        if cached and time.monotonic() - cached[0] < VENUES_TTL:
            dates, shows = cached[1]
        else:
            if not city:
                raise SourceError("BookMyShow needs the theatre's city to read its page")
            today = now_ist().date()
            dates, first = await self._venue_page(city, venue_id, today, browse=True)
            shows = list(first)
            seen = {sh.show_datetime.date() for sh in first}
            for day in sorted(d for d in dates if d >= today and d not in seen)[:OPTION_DATES - 1]:
                _, more = await self._venue_page(city, venue_id, day, browse=True)
                shows += [sh for sh in more if sh.show_datetime.date() == day]
            self._first_pages[str(venue_id)] = (time.monotonic(), (dates, shows))
        langs = sorted({s.language for s in shows if s.language})
        return theatre_screens(shows), langs, (shows[0].venue_name if shows else None)

    async def movie_languages(self, city_code: str, movie_id: str) -> list[str]:
        """Every language version BookMyShow lists for a movie in a city (empty until bookings open)."""
        code = (movie_id or "").strip().upper()
        if not re.fullmatch(r"ET\d{8}", code):
            return []
        _, _, options = await self._synopsis(city_code, code, browse=True)
        return list(options)

    # ---- shows
    async def fetch_shows(self, spec: WatchSpec) -> ShowSnapshot:
        if self._theatre_day(spec):
            return await self._theatre_day_snapshot(spec)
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
