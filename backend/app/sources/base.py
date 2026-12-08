"""The contract every ticketing source (BookMyShow, District, ...) implements.

The scheduler, diff engine and UI only ever see these normalised types, so adding
a new source means writing one adapter and nothing else.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from typing import Optional, Protocol

BOOKABLE = "bookable"
COMING_SOON = "coming_soon"
NOT_LISTED = "not_listed"


@dataclass(frozen=True)
class City:
    code: str
    name: str
    popular: bool = False


@dataclass(frozen=True)
class Movie:
    id: str
    name: str
    status: str  # bookable / coming_soon / listed
    languages: tuple[str, ...] = ()
    formats: tuple[str, ...] = ()
    url: Optional[str] = None
    release_date: Optional[date] = None
    censor: Optional[str] = None
    poster: Optional[str] = None  # portrait poster image URL from the site, if it has one


@dataclass(frozen=True)
class Venue:
    id: str
    name: str
    details: Optional[str] = None  # e.g. amenities, "Dolby Atmos, Parking"
    url: Optional[str] = None


@dataclass(frozen=True)
class Show:
    venue_id: str
    venue_name: str
    movie_id: str
    movie_name: str
    show_datetime: datetime  # IST, naive
    format: str  # e.g. "2D", "IMAX 2D", "4DX 3D", "DOLBY CINEMA 2D"
    language: Optional[str] = None
    booking_url: Optional[str] = None
    availability: Optional[str] = None  # e.g. "available", "filling fast", "sold out"
    screen: Optional[str] = None
    screen_label: Optional[str] = None  # the site's premium name for the screen, e.g. "BIGPIX"

    def key(self, source: str) -> str:
        """Identity of a show. Used for diffing and for never alerting twice."""
        return "|".join(
            [
                source,
                self.venue_id,
                self.movie_id,
                self.show_datetime.strftime("%Y-%m-%dT%H:%M"),
                self.format.upper(),
            ]
        )

    def to_dict(self) -> dict:
        d = asdict(self)
        d["show_datetime"] = self.show_datetime.isoformat()
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Show":
        names = set(cls.__dataclass_fields__)
        d = {k: v for k, v in d.items() if k in names}
        d["show_datetime"] = datetime.fromisoformat(d["show_datetime"])
        return cls(**d)


@dataclass
class ShowSnapshot:
    movie_status: str  # bookable / coming_soon / not_listed
    movie_id: Optional[str] = None
    movie_name: Optional[str] = None
    movie_url: Optional[str] = None
    shows: list[Show] = field(default_factory=list)
    # Dates the site says are on sale in this city (any theatre). Can include dates whose
    # individual shows the adapter can't see (District only shows the first date).
    open_dates: list[date] = field(default_factory=list)
    # For watched theatres where the movie is playing: dates on sale at that theatre.
    # None = the adapter didn't check theatres (no theatre filter, or not supported).
    venue_open_dates: Optional[dict[str, list[date]]] = None
    # Watched theatres not proven to play the movie (e.g. a language version the site's
    # movie page doesn't show), but with dates on sale from the movie's first open date on.
    venue_likely_dates: Optional[dict[str, list[date]]] = None
    # Every screen seen at a theatre page read during this fetch (all movies), as
    # {theatre id: (theatre name, [{"name": "AUDI 5", "formats": [...]}])}. Stored by the poller.
    venue_screens: Optional[dict[str, tuple[str, list[dict]]]] = None
    # True when the snapshot holds every movie at the watched theatres (one shared check for
    # all movies there); each watch narrows it to its own movie with adapter.narrow_snapshot.
    all_movies: bool = False


@dataclass
class WatchSpec:
    """What a watch asks for, independent of the database model."""

    city_code: str
    movie_query: str
    movie_id: Optional[str] = None
    venue_ids: list[str] = field(default_factory=list)
    formats: list[str] = field(default_factory=list)
    language: Optional[str] = None
    # Specific screens, as "<theatre id>:<screen name>" (e.g. "1022274:AUDI 5"). A theatre
    # with none of its screens listed here accepts any of its screens.
    screens: list[str] = field(default_factory=list)
    date_from: Optional[date] = None
    date_to: Optional[date] = None
    watch_id: Optional[int] = None
    stop_when_open: bool = False  # booking-only poll: stop fetching once a match is confirmed


def default_fetch_key(spec: WatchSpec) -> tuple:
    """Every field except the watch id: only identical watches share a fetch. Adapters
    whose fetch reads fewer fields define their own fetch_key (see District)."""
    return (spec.city_code, spec.movie_id, spec.movie_query.strip().lower(),
            tuple(sorted(spec.venue_ids)), tuple(sorted(f.upper() for f in spec.formats)),
            (spec.language or "").lower(), tuple(sorted(spec.screens)), spec.date_from, spec.date_to,
            spec.stop_when_open)


class SourceError(Exception):
    """A source failed. `blocked` means the site refused us (403/429/challenge)."""

    def __init__(self, message: str, *, status_code: int | None = None, blocked: bool = False,
                 retry_after: float | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.blocked = blocked
        self.retry_after = retry_after


# What a source can do beyond the basics. The API reports these per source, and the app
# switches features on by capability instead of by site name.
STRICT_WATCH = "strict_watch"  # watches name one movie, one date and one theatre
SCREENS = "screens"            # real screen names per theatre (the screen picker)
THEATRE_DAY = "theatre_day"    # one page per theatre + date lists every movie (shared checks)
SEAT_ALERTS = "seat_alerts"    # seat classes and the seat map of one show (premium)


class SourceAdapter(Protocol):
    name: str
    label: str
    capabilities: frozenset[str]

    async def list_cities(self) -> list[City]: ...

    async def search_movies(self, city_code: str, query: str) -> list[Movie]: ...

    async def list_movies(self, city_code: str, max_age: float = 900) -> tuple[float, list[Movie]]: ...

    async def list_venues(self, city_code: str) -> list[Venue]: ...

    async def fetch_shows(self, spec: WatchSpec) -> ShowSnapshot: ...

    async def aclose(self) -> None: ...


class Throttle:
    """At most one request every `min_interval` seconds, requests run one at a time."""

    def __init__(self, min_interval: float):
        self.min_interval = min_interval
        self._lock = asyncio.Lock()
        self._last = 0.0

    async def __aenter__(self):
        await self._lock.acquire()
        wait = self._last + self.min_interval - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        return self

    async def __aexit__(self, *exc):
        self._last = time.monotonic()
        self._lock.release()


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


class ListCache:
    """Lists for the watch form: one download per key even when several people ask at once,
    and an expired list is served at once while it refreshes in the background."""

    _cache_log = logging.getLogger("cinephile.sources")

    def _init_list_cache(self) -> None:
        self._locks: dict[str, asyncio.Lock] = {}
        self._refreshing: set[str] = set()
        self._tasks: set[asyncio.Task] = set()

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
                self._cache_log.info("background refresh of %s failed: %s", key, e)
            finally:
                self._refreshing.discard(key)

        task = asyncio.get_running_loop().create_task(run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
