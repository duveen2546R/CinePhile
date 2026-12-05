"""A deterministic demo source.

It lets you try the whole app (watch -> poll -> detect -> email -> live feed)
without touching a real ticketing site:

* "Dune: Part Three" is bookable from the start; on the 2nd poll an IMAX show
  appears at Demo IMAX Lower Parel.
* "Avengers: Secret Wars" is "coming soon" until the 2nd poll, then bookings open.
* `release()` adds a new show on demand (the UI has a button for it).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, time, timedelta

from ..timeutil import now_ist
from .base import BOOKABLE, COMING_SOON, NOT_LISTED, City, Movie, Show, ShowSnapshot, Venue, WatchSpec

CITIES = [City("MUMBAI", "Mumbai (demo)"), City("BANG", "Bengaluru (demo)")]

VENUES = {
    "DEMO-PVR-PHX": "Demo PVR Phoenix Palladium",
    "DEMO-IMAX-LP": "Demo IMAX Lower Parel",
    "DEMO-INOX-4DX": "Demo INOX 4DX Malad",
}

MOVIES = {
    "FAKE-DUNE3": ("Dune: Part Three", "English"),
    "FAKE-AVSW": ("Avengers: Secret Wars", "English"),
}


class FakeAdapter:
    name = "fake"
    label = "Demo source (no real site)"

    def __init__(self) -> None:
        self.polls: dict[str, int] = defaultdict(int)
        self.extra: dict[str, list[Show]] = defaultdict(list)
        self.fail_next: list[Exception] = []  # tests push errors here
        self._released = 0

    async def list_cities(self) -> list[City]:
        return CITIES

    async def search_movies(self, city_code: str, query: str) -> list[Movie]:
        q = query.lower().strip()
        out = []
        for mid, (name, lang) in MOVIES.items():
            if q and q not in name.lower():
                continue
            status = COMING_SOON if mid == "FAKE-AVSW" and self.polls[mid] < 2 else BOOKABLE
            out.append(Movie(id=mid, name=name, status=status, languages=(lang,),
                             formats=("2D", "IMAX 2D", "4DX 3D")))
        return out

    async def list_movies(self, city_code: str, max_age: float = 900) -> tuple[float, list[Movie]]:
        import time
        return time.time(), await self.search_movies(city_code, "")

    async def list_venues(self, city_code: str) -> list[Venue]:
        return [Venue(id=k, name=v) for k, v in VENUES.items()]

    def _base_day(self) -> datetime:
        return datetime.combine(now_ist().date() + timedelta(days=1), time(0, 0))

    def _show(self, mid: str, venue_id: str, hh: int, mm: int, fmt: str, day_offset: int = 0) -> Show:
        name, lang = MOVIES[mid]
        dt = self._base_day() + timedelta(days=day_offset, hours=hh, minutes=mm)
        return Show(
            venue_id=venue_id,
            venue_name=VENUES[venue_id],
            movie_id=mid,
            movie_name=name,
            show_datetime=dt,
            format=fmt,
            language=lang,
            booking_url=f"https://example.com/demo/{mid}/{venue_id}/{dt:%Y%m%d%H%M}",
            availability="available",
        )

    def release(self, movie_id: str = "FAKE-DUNE3", fmt: str = "IMAX 2D") -> Show:
        """Make a brand new show appear on the next poll."""
        self._released += 1
        show = self._show(movie_id, "DEMO-IMAX-LP", 9 + (self._released % 12), 15, fmt,
                          day_offset=1 + self._released // 12)
        self.extra[movie_id].append(show)
        return show

    async def fetch_shows(self, spec: WatchSpec) -> ShowSnapshot:
        if self.fail_next:
            raise self.fail_next.pop(0)
        mid = spec.movie_id or next(
            (k for k, (n, _) in MOVIES.items() if spec.movie_query.lower() in n.lower()), None
        )
        if mid is None:
            return ShowSnapshot(movie_status=NOT_LISTED)
        self.polls[mid] += 1
        n = self.polls[mid]
        name = MOVIES[mid][0]
        url = f"https://example.com/demo/{mid}"

        if mid == "FAKE-AVSW":
            if n < 2:
                return ShowSnapshot(COMING_SOON, mid, name, url, [])
            shows = [
                self._show(mid, "DEMO-PVR-PHX", 10, 0, "2D"),
                self._show(mid, "DEMO-INOX-4DX", 13, 30, "4DX 3D"),
            ]
        else:
            shows = [
                self._show(mid, "DEMO-PVR-PHX", 9, 30, "2D"),
                self._show(mid, "DEMO-PVR-PHX", 18, 45, "2D"),
            ]
            if n >= 2:
                shows.append(self._show(mid, "DEMO-IMAX-LP", 21, 0, "IMAX 2D"))
        shows = shows + list(self.extra[mid])
        return ShowSnapshot(BOOKABLE, mid, name, url, shows,
                            sorted({s.show_datetime.date() for s in shows}))

    async def aclose(self) -> None:
        return None
