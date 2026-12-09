"""Polling, built on the Observer pattern.

* Subject (ShowSubject): one thing to fetch from a ticketing site, e.g. District /
  Chennai / Dune: Part Three / 16 Dec / PVR Palazzo. Its key is whatever the site's
  fetch actually reads (adapter.fetch_key), so a language or screen filter, which is
  applied after the fetch, doesn't split it.
* Observer (WatchObserver): one user's watch. It is attached to the subject matching
  its watch and, on every fetch, gets the shared snapshot and runs its own filters
  (language, screens, formats), saves its own status, and emails its own owner.

So ten people watching the same movie, date and theatre cost one request per check,
not ten. One APScheduler job per subject; per-source throttling and backoff as before.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import logging

import httpx
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy.exc import IntegrityError
from sqlalchemy import delete
from sqlmodel import Session, col, select

from . import db
from .config import settings
from .diff import PreviousSnapshot, bookings_confirmed, detect
from .models import ShowEvent, Snapshot, SourceHealth, User, Watch
from .notify.bus import bus
from .notify.email import render_degraded, render_digest
from .notify.service import Mail, send_many
from .sources import get_adapter
from .sources.base import Show, ShowSnapshot, SourceError, WatchSpec, default_fetch_key
from .theatres import record_from_shows, record_screens
from .timeutil import IST, now_ist

log = logging.getLogger("cinephile.poller")

SNAPSHOTS_KEPT = 3


@dataclass
class PollResult:
    watch_id: int
    ok: bool
    skipped: str | None = None
    error: str | None = None
    movie_status: str | None = None
    show_count: int = 0
    baseline: bool = False
    new_events: list[ShowEvent] = field(default_factory=list)
    mail: Optional[Mail] = None  # this watch's alert email, sent with everyone else's at once


def spec_for(w: Watch) -> WatchSpec:
    return WatchSpec(
        city_code=w.city_code, movie_query=w.movie_query, movie_id=w.movie_id,
        venue_ids=list(w.venue_ids or []), formats=list(w.formats or []), language=w.language,
        screens=list(w.screens or []),
        date_from=w.date_from, date_to=w.date_to, watch_id=w.id, stop_when_open=True,
    )


def interval_for(w: Watch) -> int:
    return max(settings.poll_min_seconds, w.poll_seconds or settings.poll_seconds)


def watch_completed(w: Watch) -> bool:
    return not w.active and bookings_confirmed(spec_for(w), w.last_movie_status)


def date_passed(w: Watch, today: date | None = None) -> bool:
    """The watch's last date is over (IST). Watches without a date never pass."""
    last = w.date_to or w.date_from
    return bool(last and last < (today or now_ist().date()))


def watch_expired(w: Watch) -> bool:
    """Stopped because its date passed without tickets opening."""
    return not w.active and not watch_completed(w) and date_passed(w)


def _watch_json(w: Watch) -> dict:
    return {**w.model_dump(mode="json"), "completed": watch_completed(w), "expired": watch_expired(w)}


def _health(s: Session, source: str) -> SourceHealth:
    h = s.get(SourceHealth, source)
    if h is None:
        h = SourceHealth(source=source)
        s.add(h)
    return h


def _theatre_name(s: Session, source: str, city: str, venue_id: str, snap: ShowSnapshot) -> str | None:
    """A watched theatre's name, for "tickets opened" alerts (which aren't tied to one show):
    from this check's shows, else the stored theatre list, else the remembered screens."""
    from .models import SourceList, TheatreScreen
    for sh in snap.shows:
        if sh.venue_id == venue_id and sh.venue_name:
            return sh.venue_name
    row = s.get(SourceList, (source, "venues", city))
    for v in (row.items if row else []):
        if v.get("id") == venue_id and v.get("name"):
            return v["name"]
    ts = s.exec(select(TheatreScreen).where(TheatreScreen.source == source,
                                            TheatreScreen.venue_id == venue_id)).first()
    return ts.venue_name if ts and ts.venue_name else None


def push_for_events(events: list, city_name: str | None):
    """The phone alarm for a watch's new events: 'Tickets opened: Dune', theatre and date."""
    from .notify.push import Push
    from .sources import label
    if not events:
        return None
    opened = [e for e in events if e.kind == "booking_opened"]
    first = (opened or events)[0]
    # A city-wide "tickets opened" names no theatre; a show found with it usually does.
    venue = next((e.venue_name for e in [first, *events] if e.venue_name), None)
    day = next((e.show_datetime for e in [first, *events] if e.show_datetime), None)
    where = venue or city_name or first.city_code
    when = f"{day:%a %d %b}" if day else ""
    if opened:
        title = f"Tickets opened: {first.movie_name}"
    else:
        title = f"{len(events)} new show{'s' if len(events) != 1 else ''}: {first.movie_name}"
    message = " · ".join(x for x in (where, when, f"Book on {label(first.source)}") if x)
    return Push(title=title, message=message, url=first.booking_url)


def subject_key(source: str, spec: WatchSpec) -> tuple:
    """What a fetch for this watch reads. Watches with equal keys share one fetch."""
    adapter = get_adapter(source)
    key_fn = getattr(adapter, "fetch_key", None) or default_fetch_key
    return (source, key_fn(spec))


def subject_job_id(key: tuple) -> str:
    return "subject-" + hashlib.sha1(repr(key).encode()).hexdigest()[:16]


@dataclass
class WatchObserver:
    """Observer: one user's watch, notified with every snapshot its subject fetches."""

    watch_id: int
    spec: WatchSpec  # the watch's filters when the fetch started (stale-filter guard)
    user_id: int
    owner_email: str | None
    city_name: str | None
    force: bool = False  # a manual "Check now": run even if paused

    async def update(self, poller: "Poller", source: str, snap: ShowSnapshot) -> PollResult:
        return await poller._apply(self, source, snap)


@dataclass
class SeatFollowers:
    """Observer: the premium seat alerts for shows at one theatre on one date. A theatre +
    date check notifies it right after the ticket watches, and the seat alerts read the page
    that check just fetched (from the 10-second cache), so they cost no request of their own."""

    venue_id: str
    day: date

    async def update(self, poller: "Poller", source: str, snap: ShowSnapshot) -> None:
        from .seats import seat_checker
        await seat_checker.check_for(source, self.venue_id, self.day)


def theatre_day_of(key: tuple) -> Optional[tuple[date, tuple[str, ...]]]:
    """(date, theatres) if `key` is a shared theatre + date check, else None."""
    inner = key[1] if len(key) > 1 else ()
    if isinstance(inner, tuple) and len(inner) == 4 and inner[1] == "theatre-day":
        return inner[2], inner[3]
    return None


@dataclass
class ShowSubject:
    """Subject: one fetch target. Fetches once, then notifies every attached observer.

    The snapshot is shared and must be treated as read-only by observers."""

    source: str
    key: tuple
    observers: dict[int, WatchObserver] = field(default_factory=dict)
    seat_followers: list[SeatFollowers] = field(default_factory=list)

    def attach(self, obs: WatchObserver) -> None:
        self.observers[obs.watch_id] = obs

    def detach(self, watch_id: int) -> None:
        self.observers.pop(watch_id, None)

    @property
    def fetch_spec(self) -> WatchSpec:
        # Every observer's fetch reads the same fields, so any one of them describes it.
        return next(iter(self.observers.values())).spec

    async def notify(self, poller: "Poller", snap: ShowSnapshot) -> dict[int, PollResult]:
        results: dict[int, PollResult] = {}
        for wid, obs in list(self.observers.items()):
            # One watch's failure (say, a database error) must never block the others.
            async with poller._watch_locks[wid]:
                try:
                    results[wid] = await obs.update(poller, self.source, snap)
                except Exception as e:  # noqa: BLE001
                    log.exception("saving check for watch %s failed", wid)
                    results[wid] = poller._mark_watch(wid, PollResult(
                        wid, ok=False, error=f"Couldn't save this check: {e.__class__.__name__}"))
        # Everyone's alert email at the same time (capped), not one after another.
        await send_many([r.mail for r in results.values() if r.mail])
        for r in results.values():
            r.mail = None
        for followers in self.seat_followers:
            try:
                await followers.update(poller, self.source, snap)
            except Exception:  # noqa: BLE001 - seat alerts must never break ticket checks
                log.exception("seat alerts for %s on %s failed", followers.venue_id, followers.day)
        return results


class Poller:
    def __init__(self) -> None:
        self.scheduler = AsyncIOScheduler(timezone=IST)
        self._source_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._watch_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._watch_job: dict[int, str] = {}  # watch id -> its subject's job id
        # Shown on /api/health: a recent started_at after a quiet spell means the host slept.
        self.started_at = now_ist()
        self.last_keepalive: dict | None = None  # {"at", "ok", "status"/"error"}
        self.last_check_at = None  # last successful fetch from any ticketing site

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        if settings.scheduler_enabled and not self.scheduler.running:
            self.scheduler.start()
            self.sync_jobs()
            if settings.keepalive_target:
                self.scheduler.add_job(self.keepalive, IntervalTrigger(seconds=max(60, settings.keepalive_seconds),
                                                                        timezone=IST),
                                       id="keepalive", coalesce=True, max_instances=1,
                                       next_run_time=datetime.now(IST) + timedelta(seconds=30))
                log.info("keep-alive: pinging %s every %ss", settings.keepalive_target, settings.keepalive_seconds)
            # Premium seat-release alerts: one check per followed show (see app/seats.py).
            if settings.enable_seat_alerts:
                from .seats import seat_checker
                self.scheduler.add_job(seat_checker.run, IntervalTrigger(seconds=max(15, settings.poll_seconds),
                                                                         jitter=3, timezone=IST),
                                       id="seat-alerts", coalesce=True, max_instances=1,
                                       next_run_time=datetime.now(IST) + timedelta(seconds=10))
            # Watches whose date has passed stop (and move to History). At start and every 30 min.
            self.scheduler.add_job(self.expire_watches, IntervalTrigger(minutes=30, timezone=IST),
                                   id="expire-watches", coalesce=True, max_instances=1,
                                   next_run_time=datetime.now(IST) + timedelta(seconds=5))
            # City, movie and theatre lists for the watch form live in the database; any
            # list older than 12 hours is re-downloaded. Checked every 30 minutes.
            self.scheduler.add_job(self.refresh_lists, IntervalTrigger(minutes=30, timezone=IST),
                                   id="source-lists", coalesce=True, max_instances=1,
                                   next_run_time=datetime.now(IST) + timedelta(seconds=60))

    async def keepalive(self) -> bool:
        """Request our own public health URL. It goes out through Render's edge like a
        visitor's request, which is what keeps a free instance awake."""
        url = settings.keepalive_target
        try:
            async with httpx.AsyncClient(timeout=20, follow_redirects=True,
                                         headers={"User-Agent": "Cinephile keep-alive"}) as c:
                r = await c.get(url)
            self.last_keepalive = {"at": now_ist().isoformat(timespec="seconds"), "ok": r.status_code == 200,
                                   "status": r.status_code}
            if r.status_code != 200:
                log.warning("keep-alive ping to %s returned HTTP %s", url, r.status_code)
            return r.status_code == 200
        except httpx.HTTPError as e:
            self.last_keepalive = {"at": now_ist().isoformat(timespec="seconds"), "ok": False,
                                   "error": e.__class__.__name__}
            log.warning("keep-alive ping to %s failed: %s", url, e)
            return False

    def expire_watches(self) -> int:
        """Stop active watches the day after their date: tickets never opened for it, and
        checking a day that's over only wastes requests. Returns how many were stopped."""
        today = now_ist().date()
        with Session(db.engine) as s:
            due = [w for w in s.exec(select(Watch).where(Watch.active == True)).all()  # noqa: E712
                   if date_passed(w, today)]
            for w in due:
                w.active = False
                s.add(w)
            s.commit()
            payloads = [(w.user_id, _watch_json(w)) for w in due]
        if due:
            log.info("stopped %s watches whose date passed", len(due))
            self.sync_jobs()
        for user_id, data in payloads:
            bus.publish("watch", data, user_id=user_id)
        return len(due)

    async def refresh_lists(self) -> int:
        """Re-download stored city / movie / theatre lists older than 12 hours."""
        from .lists import refresh_stale
        from .sources import adapters
        try:
            n = await refresh_stale(db.engine, adapters())
        except Exception as e:  # noqa: BLE001 - a list refresh must never break polling
            log.info("list refresh failed: %s", e)
            return 0
        if n:
            log.info("refreshed %s stored lists", n)
        return n

    def shutdown(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)

    def sync_jobs(self, run_now: set[int] | None = None) -> None:
        """One job per subject: group active watches by what their fetch reads."""
        if not self.scheduler.running:
            return
        run_now = run_now or set()
        with Session(db.engine) as s:
            watches = s.exec(select(Watch).where(Watch.active == True)).all()  # noqa: E712
        groups: dict[tuple, list[Watch]] = defaultdict(list)
        for w in watches:
            groups[subject_key(w.source, spec_for(w))].append(w)
        wanted = {subject_job_id(key): (key, ws) for key, ws in groups.items()}
        for job in self.scheduler.get_jobs():
            if job.id.startswith(("subject-", "watch-")) and job.id not in wanted:
                job.remove()
        self._watch_job = {}
        for job_id, (key, ws) in wanted.items():
            for w in ws:
                self._watch_job[w.id] = job_id
            interval = min(interval_for(w) for w in ws)
            trigger = IntervalTrigger(seconds=interval, jitter=int(interval * settings.poll_jitter),
                                      timezone=IST)
            first = any(w.id in run_now or w.last_polled_at is None for w in ws)
            job = self.scheduler.get_job(job_id)
            if job is None:
                extra = {"next_run_time": datetime.now(IST) + timedelta(seconds=1)} if first else {}
                self.scheduler.add_job(
                    self.check_subject, trigger, id=job_id, args=[key], coalesce=True,
                    max_instances=1, misfire_grace_time=interval, **extra,
                )
            else:
                if job.trigger.interval.total_seconds() != interval:
                    job.reschedule(trigger)
                if any(w.id in run_now for w in ws):
                    job.modify(next_run_time=datetime.now(IST) + timedelta(seconds=1))

    def job_for(self, watch_id: int):
        """The scheduled job that checks this watch's subject, if any."""
        job_id = self._watch_job.get(watch_id)
        return self.scheduler.get_job(job_id) if job_id and self.scheduler.running else None

    def next_run(self, watch_id: int) -> datetime | None:
        job = self.job_for(watch_id)
        if job and job.next_run_time:
            return job.next_run_time.astimezone(IST).replace(tzinfo=None, microsecond=0)
        return None

    # ------------------------------------------------------------------ polling
    async def poll_watch(self, watch_id: int, force: bool = False) -> PollResult:
        """Check one watch now. Its whole subject is fetched once, so other people's
        watches on the same movie, date and theatre are updated in the same pass."""
        with Session(db.engine) as s:
            w = s.get(Watch, watch_id)
            if w is None:
                return PollResult(watch_id, ok=False, skipped="watch not found")
            if not w.active and not force:
                return PollResult(watch_id, ok=False, skipped="watch paused")
            key = subject_key(w.source, spec_for(w))
        results = await self._check(key, forced={watch_id} if force else set())
        return results.get(watch_id) or PollResult(watch_id, ok=False, skipped="watch paused")

    async def check_subject(self, key: tuple) -> dict[int, PollResult]:
        """Scheduled job: fetch a subject once and notify its observers."""
        return await self._check(key, forced=set())

    def _subject(self, key: tuple, forced: set[int]) -> ShowSubject:
        """Build the subject for `key` from the database: every active watch with that key
        (plus forced ones, even if paused) is attached as an observer."""
        source = key[0]
        subject = ShowSubject(source, key)
        with Session(db.engine) as s:
            rows = s.exec(select(Watch).where(Watch.source == source)).all()
            for w in rows:
                if not (w.active or w.id in forced):
                    continue
                spec = spec_for(w)
                if subject_key(source, spec) != key:
                    continue
                owner = s.get(User, w.user_id)
                subject.attach(WatchObserver(w.id, spec, w.user_id, owner.email if owner else None,
                                             w.city_name, force=w.id in forced))
        # Seat alerts at the same theatre on the same date observe this check too.
        day_and_venues = theatre_day_of(key)
        if day_and_venues and settings.enable_seat_alerts:
            day, venues = day_and_venues
            from .models import SeatWatch
            with Session(db.engine) as s:
                followed = {w.venue_id for w in s.exec(select(SeatWatch).where(
                    SeatWatch.source == source, SeatWatch.active == True,  # noqa: E712
                    col(SeatWatch.venue_id).in_(list(venues)))).all() if w.show_datetime.date() == day}
            subject.seat_followers = [SeatFollowers(v, day) for v in sorted(followed)]
        return subject

    def _backing_off(self, source: str) -> datetime | None:
        with Session(db.engine) as s:
            h = s.get(SourceHealth, source)
            return h.backoff_until if h and h.backoff_until and h.backoff_until > now_ist() else None

    async def _check(self, key: tuple, forced: set[int]) -> dict[int, PollResult]:
        source = key[0]
        subject = self._subject(key, forced)
        if not subject.observers:
            return {}
        adapter = get_adapter(source)
        if adapter is None:
            return {wid: self._mark_watch(wid, PollResult(wid, ok=False, error=f"unknown source {source!r}"))
                    for wid in subject.observers}
        until = self._backing_off(source)
        if until and not forced:
            msg = f"{source} is backing off until {until:%H:%M:%S}"
            return {wid: self._mark_watch(wid, PollResult(wid, ok=False, skipped=msg, error=msg))
                    for wid in subject.observers}

        async with self._source_locks[source]:
            # A queued check may have waited behind another movie's request. Honor pauses,
            # finished watches and newly imposed backoff before fetching.
            subject = self._subject(key, forced)
            if not subject.observers:
                return {}
            if not forced and self._backing_off(source):
                return {wid: PollResult(wid, ok=False, skipped="source is backing off")
                        for wid in subject.observers}
            try:
                snap = await adapter.fetch_shows(subject.fetch_spec)
            except SourceError as e:
                await self._record_failure(source, e)
                return {wid: self._mark_watch(wid, PollResult(wid, ok=False, error=str(e)))
                        for wid in subject.observers}
            except Exception as e:  # noqa: BLE001
                log.exception("fetch failed for %s", subject_job_id(key))
                err = SourceError(f"{e.__class__.__name__}: {e}")
                await self._record_failure(source, err)
                return {wid: self._mark_watch(wid, PollResult(wid, ok=False, error=str(err)))
                        for wid in subject.observers}

        # Once per fetch, however many people are watching.
        self._record_success(source)
        self.last_check_at = now_ist()
        # Every screen this check saw goes to the database (new screens, new formats, labels).
        with Session(db.engine) as s:
            if snap.venue_screens:
                for vid, (vname, screens) in snap.venue_screens.items():
                    record_screens(s, source, vid, vname, screens)
            else:  # a movie-wide check: its shows still name their screens
                record_from_shows(s, source, snap.shows)
        day_and_venues = theatre_day_of(key)
        if snap.all_movies and day_and_venues:
            # Spot movies newly opened at this theatre and date (premium "Just opened" feed).
            try:
                from .openings import record_openings
                with Session(db.engine) as s:
                    if record_openings(s, source, day_and_venues[0], day_and_venues[1], snap):
                        for uid in {o.user_id for o in subject.observers.values()}:
                            bus.publish("opening", {"venues": list(day_and_venues[1])}, user_id=uid)
            except Exception:  # noqa: BLE001 - never let the feed break a ticket check
                log.exception("recording theatre openings failed")
        return await subject.notify(self, snap)

    async def _apply(self, obs: WatchObserver, source: str, snap: ShowSnapshot) -> PollResult:
        """One observer's reaction to a fetched snapshot: its own filters, status, alerts."""
        watch_id, spec, force = obs.watch_id, obs.spec, obs.force
        user_id, owner_email, city_name = obs.user_id, obs.owner_email, obs.city_name
        if snap.all_movies:
            # A shared theatre + date check holds every movie there; keep only this watch's.
            snap = get_adapter(source).narrow_snapshot(snap, spec)
            if inspect.isawaitable(snap):  # BookMyShow may look up the movie's id group first
                snap = await snap
        result = PollResult(watch_id, ok=True, movie_status=snap.movie_status)

        with Session(db.engine, expire_on_commit=False) as s:
            w = s.get(Watch, watch_id)
            if w is None:
                return PollResult(watch_id, ok=False, skipped="watch deleted")
            if spec_for(w) != spec:
                return PollResult(watch_id, ok=False, skipped="watch filters changed")
            if not w.active and not force:
                return PollResult(watch_id, ok=False, skipped="watch paused")
            last = s.exec(
                select(Snapshot).where(Snapshot.watch_id == watch_id)
                .order_by(col(Snapshot.id).desc()).limit(1)
            ).first()
            previous = None
            if last:
                previous = PreviousSnapshot(
                    last.movie_status, set(last.show_keys),
                    shows=[Show.from_dict(d) for d in last.shows],
                    open_dates=({date.fromisoformat(x) for x in last.open_dates}
                                if last.open_dates is not None else None),
                    venue_open_dates=({v: {date.fromisoformat(x) for x in ds}
                                       for v, ds in last.venue_open_dates.items()}
                                      if last.venue_open_dates is not None else None),
                    venue_likely_dates=({v: {date.fromisoformat(x) for x in ds}
                                         for v, ds in last.venue_likely_dates.items()}
                                        if last.venue_likely_dates is not None else None),
                )
            result.baseline = previous is None

            shows, detected, status = detect(source, spec, previous, snap)
            result.show_count = len(shows)

            s.add(Snapshot(
                watch_id=watch_id, movie_status=snap.movie_status,
                show_keys=[sh.key(source) for sh in snap.shows],
                shows=[sh.to_dict() for sh in snap.shows],
                open_dates=[d.isoformat() for d in snap.open_dates],
                venue_open_dates=({v: [d.isoformat() for d in ds] for v, ds in snap.venue_open_dates.items()}
                                  if snap.venue_open_dates is not None else None),
                venue_likely_dates=({v: [d.isoformat() for d in ds] for v, ds in snap.venue_likely_dates.items()}
                                    if snap.venue_likely_dates is not None else None),
            ))
            if snap.movie_id and not w.movie_id:
                w.movie_id = snap.movie_id
            if snap.movie_name and not w.movie_name:
                w.movie_name = snap.movie_name
            w.last_polled_at = now_ist()
            w.last_movie_status = status
            result.movie_status = status
            w.last_show_count = len(shows)
            w.last_error = None
            s.add(w)
            s.commit()

            # keep the last few snapshots only
            keep = s.exec(
                select(Snapshot.id).where(Snapshot.watch_id == watch_id)
                .order_by(col(Snapshot.id).desc()).limit(SNAPSHOTS_KEPT)
            ).all()
            s.execute(delete(Snapshot).where(Snapshot.watch_id == watch_id,
                                             col(Snapshot.id).not_in(keep)))
            s.commit()

            for d in detected:
                key = f"u{user_id}|{d.dedupe_key}"
                if d.kind == "booking_opened" and d.confidence == "confirmed":
                    legacy = s.exec(select(ShowEvent).where(ShowEvent.dedupe_key == key)).first()
                    if legacy is not None and legacy.confidence == "likely":
                        # An old tentative notice must not consume the real alert.
                        key += "|confirmed"
                if s.exec(select(ShowEvent.id).where(ShowEvent.dedupe_key == key)).first():
                    continue
                sh = d.show
                venue_id = sh.venue_id if sh else (spec.venue_ids[0] if len(spec.venue_ids) == 1 else None)
                venue_name = sh.venue_name if sh else (
                    _theatre_name(s, source, spec.city_code, venue_id, snap) if venue_id else None)
                ev = ShowEvent(
                    dedupe_key=key, user_id=user_id, watch_id=watch_id, kind=d.kind, source=source,
                    city_code=spec.city_code, movie_id=d.movie_id, movie_name=d.movie_name,
                    venue_id=venue_id, venue_name=venue_name,
                    show_datetime=(sh.show_datetime if sh else
                                   datetime.combine(d.open_date, time.min) if d.open_date else None),
                    format=sh.format if sh else None, language=sh.language if sh else None,
                    booking_url=d.booking_url,
                    confidence=d.confidence if d.kind == "booking_opened" else None,
                )
                s.add(ev)
                try:
                    s.commit()
                except IntegrityError:
                    s.rollback()
                    continue
                s.refresh(ev)
                result.new_events.append(ev)
            # Persist alerts before finishing, so a failed event write cannot
            # leave an inactive watch without a recorded alert.
            if bookings_confirmed(spec, status):
                w.active = False
                s.add(w)
                s.commit()
            watch_json = _watch_json(w)

        if not watch_json["active"]:
            self.sync_jobs()

        for ev in result.new_events:
            bus.publish("show_event", ev.model_dump(mode="json"), user_id=user_id)
        bus.publish("watch", watch_json, user_id=user_id)
        if result.new_events and owner_email:
            # Sent by ShowSubject.notify together with the other followers' emails.
            result.mail = Mail("digest", render_digest(result.new_events, [owner_email], city_name,
                                                       already=result.baseline),
                               [e.id for e in result.new_events], user_id,
                               # Every ticket alert rings the phone too, including tickets that
                               # were already open when the watch was added (premium only).
                               push=push_for_events(result.new_events, city_name))
        return result

    def _mark_watch(self, watch_id: int, result: PollResult) -> PollResult:
        with Session(db.engine) as s:
            w = s.get(Watch, watch_id)
            if w is not None:
                w.last_error = result.error
                if not result.skipped:
                    w.last_polled_at = now_ist()
                s.add(w)
                s.commit()
                bus.publish("watch", _watch_json(w), user_id=w.user_id)
        return result

    # ------------------------------------------------------------------ health
    def _record_success(self, source: str) -> None:
        with Session(db.engine) as s:
            h = _health(s, source)
            changed = h.degraded or h.consecutive_failures > 0 or h.last_ok_at is None
            h.last_ok_at = now_ist()
            h.consecutive_failures = 0
            h.backoff_until = None
            h.degraded = False
            h.degraded_notified = False
            s.commit()
            if changed:
                bus.publish("source_health", h.model_dump(mode="json"))

    async def _record_failure(self, source: str, err: SourceError) -> None:
        with Session(db.engine) as s:
            h = _health(s, source)
            h.consecutive_failures += 1
            h.last_error = str(err)[:500]
            h.last_error_at = now_ist()
            base = 60 if err.blocked else 30
            delay = min(settings.max_backoff_seconds, base * 2 ** (h.consecutive_failures - 1))
            if err.retry_after:
                delay = max(delay, min(err.retry_after, settings.max_backoff_seconds))
            h.backoff_until = now_ist() + timedelta(seconds=delay)
            if err.blocked or h.consecutive_failures >= settings.failures_before_degraded:
                h.degraded = True
            notify = h.degraded and not h.degraded_notified
            if notify:
                h.degraded_notified = True
            s.commit()
            health_json = h.model_dump(mode="json")
        bus.publish("source_health", health_json)
        log.warning("%s failed (%s), backing off %ss", source, err, delay)
        if notify:
            # Tell everyone with an active watch on this source (plus the optional admin).
            with Session(db.engine) as s:
                rows = s.exec(
                    select(User.id, User.email).join(Watch, Watch.user_id == User.id)
                    .where(Watch.source == source, Watch.active == True)  # noqa: E712
                ).all()
            people = dict(rows)
            mails = [Mail("degraded", render_degraded(source, str(err), max(1, delay // 60), [addr]), user_id=uid)
                     for uid, addr in people.items()]
            admin = settings.alert_email_to.strip()
            if admin and admin.lower() not in {a.lower() for a in people.values()}:
                mails.append(Mail("degraded", render_degraded(source, str(err), max(1, delay // 60), [admin])))
            await send_many(mails)


poller = Poller()
