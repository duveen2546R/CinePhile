import asyncio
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
from ..lists import get_list, iso
from ..theatres import fresh_reads, known_screens, record_read, record_screens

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
            "capabilities": sorted(getattr(a, "capabilities", ())),
            "health": h.model_dump(mode="json") if h else None,
        })
    return out


@router.get("/sources/{name}/cities")
async def cities(name: str, s: Session = Depends(get_session)):
    """From the database (refreshed every 12 hours); downloaded once if not stored yet."""
    try:
        return (await get_list(s, _adapter(name), name, "cities")).items
    except SourceError as e:
        raise _bad_gateway(e)


_ORDER = {"bookable": 0, "listed": 0, "coming_soon": 1}


def _sorted_movies(items: list[dict]) -> list[dict]:
    return sorted(items, key=lambda m: (_ORDER.get(m.get("status"), 2),
                                        (m.get("release_date") or "") if m.get("status") == "coming_soon" else "",
                                        (m.get("name") or "").lower()))


@router.get("/sources/{name}/movies")
async def movies(name: str, city: str, q: str = "", s: Session = Depends(get_session)):
    try:
        row = await get_list(s, _adapter(name), name, "movies", city)
    except SourceError as e:
        raise _bad_gateway(e)
    q = q.lower().strip()
    return [m for m in _sorted_movies(row.items)
            if not q or q in (m.get("name") or "").lower() or q == (m.get("id") or "").lower()]


@router.get("/sources/{name}/movie-list")
async def movie_list(name: str, city: str, refresh: bool = False, s: Session = Depends(get_session)):
    """Every movie the site lists for the city, for the dropdown. Read from the database,
    which a background job refreshes every 12 hours; refresh=true downloads it live now."""
    try:
        row = await get_list(s, _adapter(name), name, "movies", city, refresh=refresh)
    except SourceError as e:
        raise _bad_gateway(e)
    return {"updated_at": iso(row.fetched_at), "movies": _sorted_movies(row.items)}


@router.get("/sources/{name}/venues")
async def venues(name: str, city: str, refresh: bool = False, s: Session = Depends(get_session),
                 user: User = Depends(current_user)):
    """Theatres from the database (refreshed every 12 hours), plus any theatre seen in this
    city's recent showtimes."""
    found: dict[str, dict] = {}
    error: SourceError | None = None
    try:
        for v in (await get_list(s, _adapter(name), name, "venues", city, refresh=refresh)).items:
            found[v["id"]] = v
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
async def watch_options(name: str, city: str, movie: str = "", venues: str = "", stored_only: bool = False,
                        s: Session = Depends(get_session)):
    """The real screens at the chosen theatres and the movie's language versions, for the
    watch form. Screens seen today are stored, then every stored screen is returned, so a
    screen idle today still shows. Only sources that can read screens offer this.

    stored_only=true answers straight from the database (no request to the site), so the
    form shows known screens at once; it then asks again without it to pick up new ones.
    `complete` says whether every theatre was read in full in the last 12 hours."""
    a = _adapter(name)
    if not hasattr(a, "theatre_options"):
        raise HTTPException(404, f"{name} doesn't list screens")
    venue_ids = [v for v in venues.split(",") if v.strip()][:5]
    if stored_only:
        reads = fresh_reads(s, name, venue_ids, any_age=True)
        fresh = fresh_reads(s, name, venue_ids)
        langs = sorted({l for r in reads.values() for l in (r.languages or [])})
        return {"languages": langs, "screens": known_screens(s, name, venue_ids),
                "complete": all(v in fresh for v in venue_ids)}
    theatre_langs: set[str] = set()
    live_error: SourceError | None = None
    # Theatres read in full in the last 12 hours are answered from the database; only the
    # others are read from the site (their first few open dates), then stored.
    stored = fresh_reads(s, name, venue_ids)
    for r in stored.values():
        theatre_langs |= set(r.languages or [])
    live_ids = [v for v in venue_ids if v not in stored]

    async def no_languages() -> list[str]:
        return []

    # Every theatre page and the movie page at once, instead of one after another.
    answers = await asyncio.gather(*(a.theatre_options(vid, city=city) for vid in live_ids),
                                   a.movie_languages(city, movie) if movie else no_languages(),
                                   return_exceptions=True)
    for vid, got in zip(live_ids, answers[:-1]):
        if isinstance(got, SourceError):  # stored screens still answer
            live_error = got
            continue
        if isinstance(got, BaseException):
            raise got
        found, langs, vname = got
        theatre_langs |= set(langs)
        record_screens(s, name, vid, vname, found)
        record_read(s, name, vid, vname, langs)
    screens = known_screens(s, name, venue_ids)
    movie_langs = answers[-1]
    if isinstance(movie_langs, SourceError):
        live_error, movie_langs = movie_langs, []
    elif isinstance(movie_langs, BaseException):
        raise movie_langs
    if live_error and not screens and not movie_langs:
        raise _bad_gateway(live_error)
    return {"languages": movie_langs or sorted(theatre_langs), "screens": screens, "complete": True}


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
        "watch_limit": settings.watch_limit_for(user.email),  # null = no limit
        "seat_watch_limit": settings.seat_limit_for(user.email),
    }


@router.post("/notifications/test")
async def send_test_email(user: User = Depends(current_user)):
    log = await send_and_log("test", render_test(user.email), user_id=user.id)
    return log.model_dump(mode="json")
