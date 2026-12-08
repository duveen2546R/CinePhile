"""Premium seat-release alerts: pick one exact show, get an email when held-back rows open."""

from __future__ import annotations

import re
from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import Session, col, select

from ..auth import current_user
from ..config import settings
from ..db import get_session
from ..models import SeatWatch, User
from ..seats import SeatObserver, SeatSubject, held_rows, seat_checker, seat_watch_json
from ..sources import get_adapter
from ..sources.base import SEAT_ALERTS, SourceError
from ..timeutil import now_ist

router = APIRouter(tags=["seats"])


def premium_user(user: User = Depends(current_user)) -> User:
    from ..payments import is_premium
    if not is_premium(user):
        raise HTTPException(403, "Seat-release alerts are a premium feature.")
    if not settings.enable_seat_alerts:
        raise HTTPException(503, "Seat-release alerts are paused right now.")
    return user


def _seat_site(source: str = "district"):
    """The ticketing site's adapter, if it offers seat maps (see base.SEAT_ALERTS)."""
    from ..sources import label
    a = get_adapter(source)
    if a is None or SEAT_ALERTS not in getattr(a, "capabilities", ()) or not hasattr(a, "cinema_sessions"):
        raise HTTPException(503, f"Seat alerts aren't available for {label(source)} right now.")
    return a


async def _movie_key(site, city: str, movie_id: str) -> str:
    """The id the site's shows carry for this movie (District: 123 for MV123; BookMyShow: EG…)."""
    key_of = getattr(site, "seat_movie_key", None)
    if key_of is None:  # an adapter without it: District's rule
        m = re.fullmatch(r"MV(\d+)", (movie_id or "").strip())
        key = m.group(1) if m else None
    else:
        try:
            key = await key_of(city, movie_id)
        except SourceError as e:
            raise HTTPException(502, str(e))
    if not key:
        raise HTTPException(422, "Pick the movie from the list.")
    return key


def _show_json(x) -> dict:
    return {
        "session_id": x.session_id, "show_datetime": x.show_datetime.isoformat(), "screen": x.screen,
        "screen_label": x.screen_label, "format": x.format, "language": x.language,
        "classes": [{"code": a.code, "label": a.label, "free": a.avail, "total": a.total, "price": a.price,
                     "availability": getattr(a, "availability", None)} for a in x.areas],
        "free": x.avail, "total": x.total,
    }


@router.get("/seat-shows")
async def seat_shows(movie: str, venue: str, day: date, source: str = "district", city: str = "",
                     user: User = Depends(premium_user)):
    """Every show of this movie at this theatre on this date: each one fixes the screen and
    the time, so picking one leaves nothing ambiguous."""
    site = _seat_site(source)
    content = await _movie_key(site, city, movie)
    try:
        shows = await site.cinema_sessions(venue, day, city=city or None)
    except SourceError as e:
        raise HTTPException(502, str(e))
    now = now_ist()
    return [_show_json(x) for x in sorted(shows, key=lambda x: x.show_datetime)
            if x.content_id == content and x.show_datetime > now]


class SeatWatchCreate(BaseModel):
    source: str = "district"
    city_code: str = Field(min_length=1)
    city_name: str | None = None
    movie_id: str = Field(min_length=1)
    venue_id: str = Field(min_length=1)
    day: date
    session_id: str = Field(min_length=1)
    seat_classes: list[str] = Field(default=[], max_length=10)


@router.get("/seat-watches")
def list_seat_watches(s: Session = Depends(get_session), user: User = Depends(current_user)):
    q = select(SeatWatch).where(SeatWatch.user_id == user.id).order_by(col(SeatWatch.id).desc())
    return [seat_watch_json(w) for w in s.exec(q).all()]


@router.post("/seat-watches", status_code=201)
async def create_seat_watch(body: SeatWatchCreate, s: Session = Depends(get_session),
                            user: User = Depends(premium_user)):
    site = _seat_site(body.source)
    # Before asking the ticketing site anything: already following it, or at the limit?
    mine = s.exec(select(SeatWatch).where(SeatWatch.user_id == user.id, SeatWatch.active == True)).all()  # noqa: E712
    if any(w.venue_id == body.venue_id and w.session_id == body.session_id for w in mine):
        raise HTTPException(409, "You're already following this show.")
    limit = settings.seat_limit_for(user.email)
    if limit is not None and len(mine) >= limit:
        raise HTTPException(409, f"You can follow up to {limit} shows for seat alerts at a time, and you already "
                                 f"follow {len(mine)}. Stop one of them to follow another.")
    content = await _movie_key(site, body.city_code, body.movie_id)
    try:
        shows = await site.cinema_sessions(body.venue_id, body.day, city=body.city_code)
    except SourceError as e:
        raise HTTPException(502, str(e))
    show = next((x for x in shows if x.session_id == body.session_id), None)
    # All four must match District's live list exactly: movie, theatre, screen and time.
    if show is None or show.content_id != content or show.show_datetime.date() != body.day:
        raise HTTPException(422, f"This show isn't on {site.label} any more. Pick the show again.")
    if show.show_datetime <= now_ist():
        raise HTTPException(422, "This show has already started.")
    known = {a.code.upper() for a in show.areas} | {a.label.upper() for a in show.areas}
    classes = [c for c in dict.fromkeys(x.strip() for x in body.seat_classes) if c]
    if any(c.upper() not in known for c in classes):
        raise HTTPException(422, "Pick seat classes from this show's list.")
    w = SeatWatch(user_id=user.id, source=body.source, city_code=body.city_code, city_name=body.city_name,
                  movie_id=show.movie_id, movie_name=show.movie_name, venue_id=body.venue_id,
                  venue_name=show.venue_name, session_id=show.session_id, show_datetime=show.show_datetime,
                  screen=show.screen, screen_label=show.screen_label, format=show.format, language=show.language,
                  booking_url=show.booking_url(), seat_classes=classes)
    s.add(w)
    s.commit()
    s.refresh(w)
    # First look at the seat map now, so the card shows which rows are held back.
    subj = SeatSubject(body.source, w.venue_id, w.session_id, w.show_datetime.date(), city_code=w.city_code)
    for other in s.exec(select(SeatWatch).where(SeatWatch.venue_id == w.venue_id, SeatWatch.session_id == w.session_id,
                                                SeatWatch.active == True)).all():  # noqa: E712
        subj.attach(SeatObserver(other.id))
    await seat_checker.check(subj)
    s.refresh(w)
    return seat_watch_json(w)


def _owned(s: Session, watch_id: int, user: User) -> SeatWatch:
    w = s.get(SeatWatch, watch_id)
    if w is None or w.user_id != user.id:
        raise HTTPException(404, "seat alert not found")
    return w


@router.post("/seat-watches/{watch_id}/stop")
def stop_seat_watch(watch_id: int, s: Session = Depends(get_session), user: User = Depends(current_user)):
    w = _owned(s, watch_id, user)
    if w.active:
        w.active, w.status = False, "stopped"
        s.add(w)
        s.commit()
        s.refresh(w)
    return seat_watch_json(w)


@router.delete("/seat-watches/{watch_id}", status_code=204)
def delete_seat_watch(watch_id: int, s: Session = Depends(get_session), user: User = Depends(current_user)):
    s.delete(_owned(s, watch_id, user))
    s.commit()


@router.get("/seat-watches/{watch_id}/held")
def held(watch_id: int, s: Session = Depends(get_session), user: User = Depends(current_user)):
    """The rows currently held back (from the last seat-map read)."""
    return _owned(s, watch_id, user).held_rows


__all__ = ["router", "held_rows"]
