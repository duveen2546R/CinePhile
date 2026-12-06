"""Screens remembered per theatre.

Every theatre page the app reads (the watch form, and each check of a dated watch) lists
the screens in use that day. They are merged into theatre_screens, so a screen idle today
is still offered, and its formats accumulate (AUDI 5: IMAX 2D + IMAX 3D).
"""

from __future__ import annotations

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
