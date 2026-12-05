"""Turn two snapshots into "something new happened" events.

Pure functions only: no database, no network, so it is easy to test.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Optional

from .sources.base import BOOKABLE, Show, ShowSnapshot, WatchSpec

BOOKING_OPENED = "booking_opened"
NEW_SHOW = "new_show"

# Per-watch status (stored in watches.last_movie_status)
SHOWS_FOUND = "bookable"        # at least one show matches every filter of the watch
DATES_OPEN = "dates_open"       # one of your dates is on sale in the city, but no matching show seen
NOT_OPEN_YET = "not_open_yet"   # on sale in the city, but not for your dates
OPEN_AT_THEATRE = "open_at_theatre"  # your date is on sale at your theatre; its times aren't visible yet
# plus COMING_SOON / NOT_LISTED from the source


@dataclass
class Detected:
    kind: str
    dedupe_key: str
    movie_id: Optional[str]
    movie_name: str
    show: Optional[Show] = None
    booking_url: Optional[str] = None
    open_date: Optional[date] = None  # for booking_opened: the date that opened (None = any date)


@dataclass
class PreviousSnapshot:
    movie_status: str
    show_keys: set[str]
    shows: list[Show] = field(default_factory=list)
    open_dates: Optional[set[date]] = None  # None: snapshot from before dates were recorded
    venue_open_dates: Optional[dict[str, set[date]]] = None  # None: theatres weren't checked


def format_matches(show_format: str, wanted: list[str]) -> bool:
    """'IMAX' matches 'IMAX 2D' and 'IMAX 3D'; '4DX' matches '4DX 3D'. Case-insensitive."""
    if not wanted:
        return True
    tokens = show_format.upper().replace("-", " ").split()
    joined = " ".join(tokens)
    for w in wanted:
        w_norm = " ".join(w.upper().replace("-", " ").split())
        if not w_norm:
            continue
        if " " in w_norm:
            if w_norm in joined:
                return True
        elif w_norm in tokens:
            return True
    return False


def apply_filters(shows: list[Show], spec: WatchSpec) -> list[Show]:
    venues = set(spec.venue_ids)
    lang = spec.language.strip().lower() if spec.language else None
    out = []
    for s in shows:
        if venues and s.venue_id not in venues:
            continue
        if not format_matches(s.format, spec.formats):
            continue
        if lang and (s.language or "").strip().lower() != lang:
            continue
        d = s.show_datetime.date()
        if spec.date_from and d < spec.date_from:
            continue
        if spec.date_to and d > spec.date_to:
            continue
        out.append(s)
    return out


def in_range(d: date, spec: WatchSpec) -> bool:
    return (spec.date_from is None or d >= spec.date_from) and (spec.date_to is None or d <= spec.date_to)


def _narrowed(spec: WatchSpec) -> bool:
    """True if the watch asks for specific theatres, formats or a language. Then a date being
    on sale somewhere in the city says nothing; only a matching show counts."""
    return bool(spec.venue_ids or spec.formats or spec.language)


def theatre_dates(spec: WatchSpec, city_dates, venue_dates) -> set[date]:
    """Your dates that are on sale at one of your theatres, for this movie."""
    if not spec.venue_ids or not venue_dates:
        return set()
    at_theatre = set().union(*(set(venue_dates.get(v, ())) for v in spec.venue_ids))
    return {d for d in at_theatre & set(city_dates or ()) if in_range(d, spec)}


def watch_status(spec: WatchSpec, snap: ShowSnapshot, matching: list[Show]) -> str:
    if matching:
        return SHOWS_FOUND
    if snap.movie_status != BOOKABLE:
        return snap.movie_status  # coming_soon / not_listed
    if theatre_dates(spec, snap.open_dates, snap.venue_open_dates):
        return OPEN_AT_THEATRE
    if any(in_range(d, spec) for d in snap.open_dates):
        return DATES_OPEN
    return NOT_OPEN_YET


def _open_buckets(spec: WatchSpec, shows: list[Show], open_dates: set[date] | None,
                  venue_dates=None) -> set:
    """Which of the watch's dates count as 'bookings open'. Without a date range the
    whole watch is one bucket (None): open as soon as anything matching is on sale."""
    dates = {s.show_datetime.date() for s in shows}
    if open_dates and not _narrowed(spec):
        dates |= {d for d in open_dates if in_range(d, spec)}
    dates |= theatre_dates(spec, open_dates, venue_dates)
    dates = {d for d in dates if in_range(d, spec)}
    if spec.date_from is None and spec.date_to is None:
        return {None} if dates else set()
    return dates


def detect(
    source: str,
    spec: WatchSpec,
    previous: Optional[PreviousSnapshot],
    current: ShowSnapshot,
) -> tuple[list[Show], list[Detected], str]:
    """Return (matching shows, new events, watch status).

    The first poll of a watch (previous is None) only records a baseline: no events.
    "Bookings open" fires only when one of the watch's own dates opens, counting only
    shows that match its theatres, formats and language.
    """
    shows = apply_filters(current.shows, spec)
    status = watch_status(spec, current, shows)
    if previous is None:
        return shows, [], status

    events: list[Detected] = []
    movie_id = current.movie_id or spec.movie_id or spec.movie_query
    movie_name = current.movie_name or spec.movie_query

    known = previous.open_dates is not None and not (
        spec.venue_ids and current.venue_open_dates is not None and previous.venue_open_dates is None)
    if known:  # older snapshots: dates unknown, don't guess
        before = _open_buckets(spec, apply_filters(previous.shows, spec), previous.open_dates,
                               previous.venue_open_dates)
        now = _open_buckets(spec, shows, set(current.open_dates), current.venue_open_dates)
        for d in sorted(now - before, key=lambda x: (x is not None, x)):
            day = d.isoformat() if d else "any"
            events.append(Detected(
                kind=BOOKING_OPENED,
                dedupe_key=f"{source}|booking_opened|{spec.city_code}|{movie_id}|{day}|w{spec.watch_id}",
                movie_id=movie_id, movie_name=movie_name,
                booking_url=current.movie_url, open_date=d,
            ))

    seen: set[str] = set()
    for s in shows:
        k = s.key(source)
        if k in previous.show_keys or k in seen:
            continue
        seen.add(k)
        events.append(Detected(kind=NEW_SHOW, dedupe_key=k, movie_id=s.movie_id,
                               movie_name=s.movie_name, show=s, booking_url=s.booking_url))
    return shows, events, status
