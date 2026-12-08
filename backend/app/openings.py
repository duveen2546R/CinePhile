"""The Openings feed.

* Your openings: each of your watches whose tickets opened, as one card with its show times
  (from the watch's latest check, filtered to its language and screens). Past shows and past
  dates are left out, so everything listed can still be booked.
* Just opened at your theatres (premium): every theatre + date check already reads the
  theatre's full page, which lists every movie there. When a movie appears that wasn't there
  before, it's recorded once (shared) and shown to premium users watching that theatre and
  date. No extra requests to the ticketing site.
"""

from __future__ import annotations

import logging
from datetime import date

from sqlmodel import Session, col, select

from .diff import apply_filters
from .models import ShowEvent, Snapshot, TheatreDayMovies, TheatreOpening, User, Watch
from .sources import get_adapter
from .sources.base import Show, ShowSnapshot
from .timeutil import now_ist

log = logging.getLogger("cinephile.openings")


def show_chip(sh: Show) -> dict:
    return {"time": sh.show_datetime.isoformat(), "screen": sh.screen, "label": sh.screen_label,
            "format": sh.format, "language": sh.language, "availability": sh.availability}


# --------------------------------------------------------------------------- recording


def record_openings(s: Session, source: str, day: date, venues: tuple[str, ...], snap: ShowSnapshot) -> list[TheatreOpening]:
    """Compare the movies at each checked theatre with last time; save the newcomers.

    The first check of a theatre + date only records what's there (no flood of openings for
    everything already playing). Returns the openings found now."""
    found: list[TheatreOpening] = []
    for vid in venues:
        shows = [sh for sh in snap.shows if sh.venue_id == vid and sh.show_datetime.date() == day]
        present = {sh.movie_id for sh in shows}
        row = s.get(TheatreDayMovies, (source, vid, day))
        if row is None:
            s.add(TheatreDayMovies(source=source, venue_id=vid, day=day, movie_ids=sorted(present)))
            continue
        known = set(row.movie_ids or [])
        for movie_id in sorted(present - known):
            mine = sorted((sh for sh in shows if sh.movie_id == movie_id), key=lambda x: x.show_datetime)
            if s.get(TheatreOpening, (source, vid, day, movie_id)):
                continue
            o = TheatreOpening(source=source, venue_id=vid, day=day, movie_id=movie_id,
                               movie_name=mine[0].movie_name or movie_id, venue_name=mine[0].venue_name,
                               shows=[show_chip(sh) for sh in mine], booking_url=mine[0].booking_url)
            s.add(o)
            found.append(o)
        row.movie_ids = sorted(known | present)  # a movie that drops out and returns isn't "new"
        row.checked_at = now_ist()
        s.add(row)
    s.commit()
    return found


# --------------------------------------------------------------------------- the feed


def my_openings(s: Session, user: User, limit: int = 50) -> list[dict]:
    """One card per watch whose tickets opened, with its still-bookable show times."""
    from .scheduler import spec_for

    now = now_ist()
    events = s.exec(select(ShowEvent).where(ShowEvent.user_id == user.id, ShowEvent.kind == "booking_opened")
                    .order_by(col(ShowEvent.id).desc()).limit(limit * 3)).all()
    cards, seen = [], set()
    for e in events:
        day = e.show_datetime.date() if e.show_datetime else None
        if day is not None and day < now.date():
            continue  # that date is over
        key = (e.watch_id, day)
        if key in seen:
            continue
        seen.add(key)
        chips: list[dict] = []
        w = s.get(Watch, e.watch_id) if e.watch_id else None
        if w is not None:
            last = s.exec(select(Snapshot).where(Snapshot.watch_id == w.id)
                          .order_by(col(Snapshot.id).desc()).limit(1)).first()
            if last is not None:
                shows = apply_filters([Show.from_dict(d) for d in last.shows], spec_for(w))
                chips = [show_chip(sh) for sh in sorted(shows, key=lambda x: x.show_datetime)
                         if sh.show_datetime > now and (day is None or sh.show_datetime.date() == day)]
                if shows and not chips:
                    continue  # every show has already started
        cards.append({
            "id": e.id, "watch_id": e.watch_id, "source": e.source, "city": w.city_name if w else e.city_code,
            "movie_id": e.movie_id, "movie_name": e.movie_name, "venue_name": e.venue_name, "day": day.isoformat() if day else None,
            "found_at": e.detected_at.isoformat(), "booking_url": e.booking_url, "shows": chips,
        })
        if len(cards) >= limit:
            break
    return cards


def nearby_openings(s: Session, user: User, limit: int = 50) -> list[dict]:
    """Premium: other movies newly opened at the theatres and dates the user is watching."""
    now = now_ist()
    watched: dict[tuple[str, str, date], set[str]] = {}
    for w in s.exec(select(Watch).where(Watch.user_id == user.id)).all():
        day = w.date_from if w.date_from and w.date_to in (None, w.date_from) else None
        if day is None or day < now.date():
            continue
        for vid in w.venue_ids or []:
            mine = watched.setdefault((w.source, vid, day), set())
            mine.add(w.movie_id or "")
            # A site may list theatre shows under another id for the same movie (BookMyShow
            # groups every language and format of a movie under one EG… id).
            key_of = getattr(get_adapter(w.source), "movie_key", None)
            if key_of and w.movie_id:
                mine.add(key_of(w.movie_id))
    if not watched:
        return []
    rows = s.exec(select(TheatreOpening).where(col(TheatreOpening.venue_id).in_({k[1] for k in watched}),
                                               TheatreOpening.day >= now.date())
                  .order_by(col(TheatreOpening.found_at).desc())).all()
    out = []
    for o in rows:
        mine = watched.get((o.source, o.venue_id, o.day))
        if mine is None or o.movie_id in mine:
            continue  # not a theatre + date they watch, or their own movie (it has its own alert)
        shows = [x for x in (o.shows or []) if x.get("time", "") > now.isoformat()]
        if not shows:
            continue
        out.append({"movie_id": o.movie_id, "movie_name": o.movie_name, "venue_name": o.venue_name,
                    "day": o.day.isoformat(), "found_at": o.found_at.isoformat(), "booking_url": o.booking_url,
                    "shows": shows, "source": o.source})
        if len(out) >= limit:
            break
    return out


def seat_releases(s: Session, user: User, limit: int = 30) -> list[dict]:
    """Premium: followed shows whose held-back rows were released, with how many seats are
    free in each of those rows now (from the latest seat-map read). Shows that have started,
    and rows that have filled up again, drop off."""
    from .models import SeatSnapshot, SeatWatch

    now = now_ist()
    watches = s.exec(select(SeatWatch).where(SeatWatch.user_id == user.id, SeatWatch.show_datetime > now)
                     .order_by(col(SeatWatch.id).desc())).all()
    out = []
    for w in watches:
        if not w.released_rows:
            continue
        snap = s.get(SeatSnapshot, (w.source, w.venue_id, w.session_id))
        current = {f"{r['area']}:{r['row']}": r for r in ((snap.seat_rows if snap else None) or [])}
        counts = (snap.counts if snap else None) or {}
        entries = list(w.released_rows)
        # Row letters found after a count-based alert replace it for that seat class.
        named = {(e["area"].upper(), e.get("released_at", "")) for e in entries if e.get("kind", "row") == "row"}
        latest_count: dict[str, dict] = {}
        for e in entries:
            if e.get("kind") == "count":
                latest_count[e["area"]] = e  # newest per class wins
        rows = []
        for r in entries:
            if r.get("kind") == "count":
                if latest_count.get(r["area"]) is not r:
                    continue
                if any(area == r["area"].upper() and at >= r.get("released_at", "") for area, at in named):
                    continue
                free, total = counts.get(r["area"], [r["free"], r["total"]])
                if free <= 0:
                    continue
                rows.append({"kind": "count", "area": r.get("area_label") or r["area"], "row": None,
                             "free": free, "total": total, "gained": r.get("gained"),
                             "released_at": r.get("released_at")})
                continue
            live = current.get(f"{r['area']}:{r['row']}")
            free = live["free"] if live else r["free"]
            if free <= 0:
                continue  # filled up again
            rows.append({"kind": "row", "area": r.get("area_label") or r["area"], "row": r["row"], "free": free,
                         "total": r["total"], "released_at": r.get("released_at")})
        if not rows:
            continue
        latest = max((x["released_at"] or "" for x in rows), default="")
        out.append({
            "id": w.id, "movie_name": w.movie_name, "venue_name": w.venue_name, "screen": w.screen,
            "screen_label": w.screen_label, "format": w.format, "language": w.language,
            "show_datetime": w.show_datetime.isoformat(), "booking_url": w.booking_url,
            "released_at": latest or None,
            "counts_at": (max(x for x in (snap.rows_at, snap.counts_at) if x).isoformat()
                          if snap and (snap.rows_at or snap.counts_at) else None), "rows": rows,
        })
    out.sort(key=lambda x: x["released_at"] or "", reverse=True)
    return out[:limit]
