from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import delete
from sqlmodel import Session, col, select

from ..auth import current_user
from ..db import get_session
from ..models import Snapshot, User, Watch
from ..schemas import FILTER_FIELDS, WatchCreate, WatchUpdate, is_strict_watch, strict_watch_problem
from ..sources import label as source_label
from ..scheduler import date_passed, interval_for, poller, watch_completed, watch_expired
from ..sources import adapters

router = APIRouter(prefix="/watches", tags=["watches"])


def _check_watch_limit(s: Session, user: User, starting: Watch | None = None) -> None:
    """Refuse a new (or restarted) watch beyond the account's limit, saying why."""
    from ..config import settings
    limit = settings.watch_limit_for(user.email)
    if limit is None:
        return
    running = s.exec(select(Watch.id).where(Watch.user_id == user.id, Watch.active == True)).all()  # noqa: E712
    if starting is not None and starting.id in running:
        return  # already running: changing it doesn't add one
    if len(running) >= limit:
        raise HTTPException(409, f"You can watch up to {limit} movies at a time, and you already have {len(running)}. "
                                 "Stop or delete one of your watches to add another.")


def _owned(s: Session, watch_id: int, user: User) -> Watch:
    w = s.get(Watch, watch_id)
    if not w or w.user_id != user.id:
        raise HTTPException(404, "watch not found")
    return w


def _out(w: Watch) -> dict:
    d = w.model_dump(mode="json")
    nxt = poller.next_run(w.id) if w.active else None
    d["next_poll_at"] = nxt.isoformat() if nxt else None
    d["interval_seconds"] = interval_for(w)
    d["completed"] = watch_completed(w)
    d["expired"] = watch_expired(w)
    # Strict watches show two answers only: Tickets Opened / Tickets Not Yet Released.
    d["strict"] = is_strict_watch(w.source, w.movie_id, w.venue_ids, w.date_from, w.date_to, w.formats)
    return d


@router.get("")
def list_watches(s: Session = Depends(get_session), user: User = Depends(current_user)):
    q = select(Watch).where(Watch.user_id == user.id).order_by(col(Watch.id).desc())
    return [_out(w) for w in s.exec(q).all()]


@router.post("", status_code=201)
def create_watch(body: WatchCreate, s: Session = Depends(get_session),
                 user: User = Depends(current_user)):
    if body.source not in adapters():
        raise HTTPException(400, f"unknown source {body.source!r}")
    _check_watch_limit(s, user)
    w = Watch(**body.model_dump(), user_id=user.id)
    w.formats = [f.strip() for f in w.formats if f.strip()]
    s.add(w)
    s.commit()
    s.refresh(w)
    poller.sync_jobs(run_now={w.id})
    return _out(w)


@router.get("/{watch_id}")
def get_watch(watch_id: int, s: Session = Depends(get_session),
              user: User = Depends(current_user)):
    w = _owned(s, watch_id, user)
    out = _out(w)
    snap = s.exec(select(Snapshot).where(Snapshot.watch_id == watch_id)
                  .order_by(col(Snapshot.id).desc()).limit(1)).first()
    out["latest_shows"] = snap.shows if snap else []
    return out


@router.patch("/{watch_id}")
def update_watch(watch_id: int, body: WatchUpdate, s: Session = Depends(get_session),
                 user: User = Depends(current_user)):
    w = _owned(s, watch_id, user)
    changes = body.model_dump(exclude_unset=True)
    strict = is_strict_watch(w.source, w.movie_id, w.venue_ids, w.date_from, w.date_to, w.formats)
    if strict:
        changes.pop("formats", None)
        if "date_from" in changes and "date_to" not in changes:
            changes["date_to"] = changes["date_from"]
    rebaseline = any(k in FILTER_FIELDS and getattr(w, k) != v for k, v in changes.items())
    # Resuming a paused or finished watch (or changing its filters, which restarts it) counts
    # towards the limit like a new one.
    if not w.active and (changes.get("active") is True or (rebaseline and "active" not in changes)):
        _check_watch_limit(s, user, starting=w)
    for k, v in changes.items():
        setattr(w, k, v)
    if w.date_from and w.date_to and w.date_to < w.date_from:
        raise HTTPException(422, "date_to is before date_from")
    if w.active and date_passed(w):
        raise HTTPException(422, "This date has passed. Choose a later date to watch again.")
    if strict and changes.get("active", True) is not False:
        problem = strict_watch_problem(w.movie_id, list(w.venue_ids or []), w.date_from, w.date_to,
                                       w.language, list(w.screens or []), site=source_label(w.source))
        if problem:
            raise HTTPException(422, problem)
    if rebaseline:
        s.execute(delete(Snapshot).where(Snapshot.watch_id == watch_id))
        w.last_polled_at = None
        w.last_movie_status = None
        w.last_show_count = None
        w.last_error = None
        if "active" not in changes:
            w.active = True
    s.add(w)
    s.commit()
    s.refresh(w)
    poller.sync_jobs(run_now={w.id} if (rebaseline or changes.get("active")) else None)
    return _out(w)


@router.delete("/{watch_id}", status_code=204)
def delete_watch(watch_id: int, s: Session = Depends(get_session),
                 user: User = Depends(current_user)):
    w = _owned(s, watch_id, user)
    s.execute(delete(Snapshot).where(Snapshot.watch_id == watch_id))
    s.delete(w)
    s.commit()
    poller.sync_jobs()


@router.post("/{watch_id}/poll")
async def poll_now(watch_id: int, s: Session = Depends(get_session),
                   user: User = Depends(current_user)):
    _owned(s, watch_id, user)
    r = await poller.poll_watch(watch_id, force=True)
    if r.skipped == "watch not found":
        raise HTTPException(404, "watch not found")
    return {
        "ok": r.ok, "error": r.error, "skipped": r.skipped, "baseline": r.baseline,
        "movie_status": r.movie_status, "show_count": r.show_count,
        "new_events": [e.model_dump(mode="json") for e in r.new_events],
    }
