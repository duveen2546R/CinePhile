"""Screens remembered per theatre.

Every theatre page the app reads (the watch form, and each check of a dated watch) lists
the screens in use that day. They are merged into theatre_screens, so a screen idle today
is still offered, and its formats accumulate (AUDI 5: IMAX 2D + IMAX 3D).
"""

from __future__ import annotations

from datetime import timedelta

import logging
import re

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from .models import TheatreScreen
from .timeutil import now_ist

log = logging.getLogger("cinephile.theatres")


def normalise(screen: str) -> str:
    return " ".join((screen or "").upper().split())


def _order(name: str):
    num = re.search(r"\d+", name)
    return (int(num.group()) if num else 10_000, name)


def record_screens(s: Session, source: str, venue_id: str, venue_name: str | None,
                   screens: list[dict]) -> None:
    """Upsert the screens seen at one theatre. Never raises: it only helps the form."""
    seen = {normalise(x["name"]): set(x.get("formats") or []) for x in screens if normalise(x.get("name", ""))}
    labels = {normalise(x["name"]): x.get("label") for x in screens if x.get("label")}
    if not seen:
        return
    try:
        rows = {r.screen: r for r in s.exec(select(TheatreScreen).where(
            TheatreScreen.source == source, TheatreScreen.venue_id == str(venue_id),
            col(TheatreScreen.screen).in_(list(seen)))).all()}
        now = now_ist()
        for name, formats in seen.items():
            row = rows.get(name) or TheatreScreen(source=source, venue_id=str(venue_id), screen=name,
                                                  first_seen=now)
            row.formats = sorted(set(row.formats or []) | formats)
            row.last_seen = now
            row.venue_name = venue_name or row.venue_name
            row.label = labels.get(name) or row.label  # a label, once seen, is kept
            s.add(row)
        s.commit()
    except IntegrityError:  # another check inserted the same screen first
        s.rollback()
    except Exception:  # noqa: BLE001
        s.rollback()
        log.exception("could not store screens for %s/%s", source, venue_id)


def record_from_shows(s: Session, source: str, shows) -> int:
    """Store every screen in a list of shows (Show or seat-alert sessions), per theatre.
    Called by every check that sees screens, so new screens, new formats on a screen and
    premium labels reach the database the first time any check sees them. Returns the
    number of theatres updated."""
    from .sources.base import theatre_screens
    by_venue: dict[str, list] = {}
    names: dict[str, str] = {}
    for sh in shows or []:
        vid = str(getattr(sh, "venue_id", None) or getattr(sh, "cinema_id", None) or "")
        if vid and getattr(sh, "screen", None):
            by_venue.setdefault(vid, []).append(sh)
            names.setdefault(vid, getattr(sh, "venue_name", None))
    for vid, venue_shows in by_venue.items():
        record_screens(s, source, vid, names.get(vid), theatre_screens(venue_shows))
    return len(by_venue)


def known_screens(s: Session, source: str, venue_ids: list[str]) -> list[dict]:
    """[{venue_id, name, formats, last_seen}] stored for these theatres, screen-number order."""
    if not venue_ids:
        return []
    rows = s.exec(select(TheatreScreen).where(TheatreScreen.source == source,
                                              col(TheatreScreen.venue_id).in_([str(v) for v in venue_ids]))).all()
    order = {str(v): i for i, v in enumerate(venue_ids)}
    rows = sorted(rows, key=lambda r: (order.get(r.venue_id, 99), _order(r.screen)))
    return [{"venue_id": r.venue_id, "name": r.screen, "label": r.label, "formats": list(r.formats or []),
             "last_seen": r.last_seen.isoformat()} for r in rows]


# --------------------------------------------------------------------------- full reads

READ_FRESH = timedelta(hours=12)  # a theatre's screens are read from the site again after this


def fresh_reads(s: Session, source: str, venue_ids: list[str], any_age: bool = False) -> dict[str, "TheatreRead"]:
    """Theatres whose screens were read in full within READ_FRESH (or ever, with any_age):
    {venue id: read}. Empty if the theatre_reads table doesn't exist yet (then the form reads live)."""
    from datetime import datetime
    from .models import TheatreRead
    if not venue_ids:
        return {}
    cutoff = datetime.min if any_age else now_ist() - READ_FRESH
    try:
        rows = s.exec(select(TheatreRead).where(TheatreRead.source == source,
                                                col(TheatreRead.venue_id).in_([str(v) for v in venue_ids]))).all()
    except Exception:  # noqa: BLE001 - table not created yet (run `make db-schema`)
        s.rollback()
        return {}
    return {r.venue_id: r for r in rows if r.read_at >= cutoff}


def record_read(s: Session, source: str, venue_id: str, venue_name: str | None, languages: list[str]) -> None:
    """Remember that this theatre was just read in full. Never raises: it only saves requests."""
    from .models import TheatreRead
    try:
        row = s.get(TheatreRead, (source, str(venue_id))) or TheatreRead(source=source, venue_id=str(venue_id))
        row.venue_name = venue_name or row.venue_name
        row.languages = sorted(set(languages))
        row.read_at = now_ist()
        s.add(row)
        s.commit()
    except Exception:  # noqa: BLE001 - table missing or a parallel insert: the next read retries
        s.rollback()
