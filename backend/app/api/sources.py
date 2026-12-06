from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlmodel import Session, col, select

from ..config import settings
from ..auth import current_user
from ..db import get_session
from ..models import Snapshot, SourceHealth, User, Watch
from ..notify.email import email_configured, email_provider_label, render_test
from ..notify.service import send_and_log
from ..sources import adapters, get_adapter
from ..sources.base import SourceError
from ..sources.fake import FakeAdapter
from ..theatres import known_screens, record_screens

router = APIRouter(tags=["sources"], dependencies=[Depends(current_user)])


def _adapter(name: str):
    a = get_adapter(name)
    if a is None:
        raise HTTPException(404, f"unknown source {name!r}")
    return a


def _bad_gateway(e: SourceError) -> HTTPException:
    return HTTPException(502, str(e))


@router.get("/sources")
def list_sources(s: Session = Depends(get_session)):
    out = []
    for name, a in adapters().items():
        h = s.get(SourceHealth, name)
        out.append({
            "name": name,
            "label": a.label,
            "health": h.model_dump(mode="json") if h else None,
        })
    return out


@router.get("/sources/{name}/cities")
async def cities(name: str):
    try:
        return [asdict(c) for c in await _adapter(name).list_cities()]
    except SourceError as e:
        raise _bad_gateway(e)


@router.get("/sources/{name}/movies")
async def movies(name: str, city: str, q: str = ""):
    try:
        return [asdict(m) for m in await _adapter(name).search_movies(city, q)]
    except SourceError as e:
        raise _bad_gateway(e)


@router.get("/sources/{name}/movie-list")
async def movie_list(name: str, city: str, refresh: bool = False):
    """Every movie the site lists for the city, for the dropdown. Cached for up to 15 min
    (a background job keeps cities with active watches fresh); refresh=true forces a reload."""
    try:
        fetched_at, movies = await _adapter(name).list_movies(city, max_age=0 if refresh else 900)
    except SourceError as e:
        raise _bad_gateway(e)
    order = {"bookable": 0, "listed": 0, "coming_soon": 1}
    movies = sorted(movies, key=lambda m: (order.get(m.status, 2),
                                           m.release_date.isoformat() if m.status == "coming_soon" and m.release_date else "",
                                           m.name.lower()))
    from datetime import datetime
    from ..timeutil import IST
    return {
        "updated_at": datetime.fromtimestamp(fetched_at, IST).replace(tzinfo=None, microsecond=0).isoformat(),
        "movies": [asdict(m) for m in movies],
    }


@router.get("/sources/{name}/venues")
async def venues(name: str, city: str, s: Session = Depends(get_session),
                 user: User = Depends(current_user)):
    """Venues from the source plus every venue seen in this city's recent showtimes."""
    found: dict[str, dict] = {}
    error: SourceError | None = None
    try:
        for v in await _adapter(name).list_venues(city):
            found[v.id] = asdict(v)
    except SourceError as e:
        error = e
    watch_ids = s.exec(select(Watch.id).where(Watch.source == name, Watch.city_code == city,
                                         Watch.user_id == user.id)).all()
    if watch_ids:
        for snap in s.exec(select(Snapshot).where(col(Snapshot.watch_id).in_(watch_ids))).all():
            for sh in snap.shows:
                found.setdefault(sh["venue_id"], {"id": sh["venue_id"], "name": sh["venue_name"],
                                                  "details": None, "url": None})
    if not found and error is not None:
        raise _bad_gateway(error)
    return sorted(found.values(), key=lambda x: x["name"].lower())


@router.get("/sources/{name}/watch-options")
async def watch_options(name: str, city: str, movie: str = "", venues: str = "",
                        s: Session = Depends(get_session)):
    """The real screens at the chosen theatres and the movie's language versions, for the
    watch form. Screens seen today are stored, then every stored screen is returned, so a
    screen idle today still shows. Only sources that can read screens offer this (District)."""
    a = _adapter(name)
    if not hasattr(a, "theatre_options"):
        raise HTTPException(404, f"{name} doesn't list screens")
    venue_ids = [v for v in venues.split(",") if v.strip()][:5]
    theatre_langs: set[str] = set()
    live_error: SourceError | None = None
    for vid in venue_ids:
        try:
            found, langs, vname = await a.theatre_options(vid)
        except SourceError as e:  # stored screens still answer
            live_error = e
            continue
        theatre_langs |= set(langs)
        record_screens(s, name, vid, vname, found)
    screens = known_screens(s, name, venue_ids)
    try:
        movie_langs = await a.movie_languages(city, movie) if movie else []
    except SourceError as e:
        live_error, movie_langs = e, []
    if live_error and not screens and not movie_langs:
        raise _bad_gateway(live_error)
    return {"languages": movie_langs or sorted(theatre_langs), "screens": screens}


@router.post("/sources/fake/release")
def fake_release(movie_id: str = "FAKE-DUNE3", format: str = "IMAX 2D"):
    """Demo only: make a new show appear on the demo source's next poll."""
    a = get_adapter("fake")
    if not isinstance(a, FakeAdapter):
        raise HTTPException(404, "the demo source is disabled")
    show = a.release(movie_id, format)
    return show.to_dict()


@router.get("/settings")
def get_settings(user: User = Depends(current_user)):
    return {
        "email_configured": email_configured(),
        "email_provider": email_provider_label(),
        "alert_email_to": user.email,
        "poll_seconds": settings.poll_seconds,
        "poll_min_seconds": settings.poll_min_seconds,
        "source_min_interval_seconds": settings.source_min_interval_seconds,
        "scheduler_enabled": settings.scheduler_enabled,
    }


@router.post("/notifications/test")
async def send_test_email(user: User = Depends(current_user)):
    log = await send_and_log("test", render_test(user.email), user_id=user.id)
    return log.model_dump(mode="json")
