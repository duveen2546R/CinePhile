"""Polling: one APScheduler job per active watch, per-source throttling and backoff."""

from __future__ import annotations

import asyncio
import logging

import httpx
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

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
from .notify.service import send_and_log
from .sources import get_adapter
from .sources.base import Show, SourceError, WatchSpec
from .theatres import record_screens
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


def _watch_json(w: Watch) -> dict:
    return {**w.model_dump(mode="json"), "completed": watch_completed(w)}


def _health(s: Session, source: str) -> SourceHealth:
    h = s.get(SourceHealth, source)
    if h is None:
        h = SourceHealth(source=source)
        s.add(h)
    return h


class Poller:
    def __init__(self) -> None:
        self.scheduler = AsyncIOScheduler(timezone=IST)
        self._source_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._watch_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)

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
            self.scheduler.add_job(self.refresh_movie_lists, IntervalTrigger(minutes=15, timezone=IST),
                                   id="movie-lists", coalesce=True, max_instances=1,
                                   next_run_time=datetime.now(IST) + timedelta(seconds=20))

    async def keepalive(self) -> bool:
        """Request our own public health URL. It goes out through Render's edge like a
        visitor's request, which is what keeps a free instance awake."""
        url = settings.keepalive_target
        try:
            async with httpx.AsyncClient(timeout=20, follow_redirects=True,
                                         headers={"User-Agent": "Cinephile keep-alive"}) as c:
                r = await c.get(url)
            if r.status_code != 200:
                log.warning("keep-alive ping to %s returned HTTP %s", url, r.status_code)
            return r.status_code == 200
        except httpx.HTTPError as e:
            log.warning("keep-alive ping to %s failed: %s", url, e)
            return False

    async def refresh_movie_lists(self) -> None:
        """Keep each city's movie dropdown current: new releases, advance bookings, removals."""
        with Session(db.engine) as s:
            pairs = set(s.exec(select(Watch.source, Watch.city_code)
                               .where(Watch.active == True)).all())  # noqa: E712
        for source, city in sorted(pairs):
            adapter = get_adapter(source)
            if adapter is None or source == "fake":
                continue
            h = None
            with Session(db.engine) as s:
                h = s.get(SourceHealth, source)
                if h and h.backoff_until and h.backoff_until > now_ist():
                    continue
            try:
                async with self._source_locks[source]:
                    await adapter.list_movies(city, max_age=0)
            except Exception as e:  # noqa: BLE001 - a list refresh must never break polling
                log.info("movie list refresh failed for %s/%s: %s", source, city, e)

    def shutdown(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)

    def sync_jobs(self, run_now: set[int] | None = None) -> None:
        """Make the scheduled jobs match the active watches in the database."""
        if not self.scheduler.running:
            return
        run_now = run_now or set()
        with Session(db.engine) as s:
            watches = s.exec(select(Watch).where(Watch.active == True)).all()  # noqa: E712
        wanted = {f"watch-{w.id}": w for w in watches}
        for job in self.scheduler.get_jobs():
            if job.id.startswith("watch-") and job.id not in wanted:
                job.remove()
        for job_id, w in wanted.items():
            interval = interval_for(w)
            trigger = IntervalTrigger(seconds=interval, jitter=int(interval * settings.poll_jitter),
                                      timezone=IST)
            job = self.scheduler.get_job(job_id)
            first = w.id in run_now or w.last_polled_at is None
            if job is None:
                extra = {"next_run_time": datetime.now(IST) + timedelta(seconds=1)} if first else {}
                self.scheduler.add_job(
                    self.poll_watch, trigger, id=job_id, args=[w.id], coalesce=True,
                    max_instances=1, misfire_grace_time=interval, **extra,
                )
            else:
                if job.trigger.interval.total_seconds() != interval:
                    job.reschedule(trigger)
                if w.id in run_now:
                    job.modify(next_run_time=datetime.now(IST) + timedelta(seconds=1))

    def next_run(self, watch_id: int) -> datetime | None:
        job = self.scheduler.get_job(f"watch-{watch_id}") if self.scheduler.running else None
        if job and job.next_run_time:
            return job.next_run_time.astimezone(IST).replace(tzinfo=None, microsecond=0)
        return None

    # ------------------------------------------------------------------ polling
    async def poll_watch(self, watch_id: int, force: bool = False) -> PollResult:
        # Manual checks and scheduled checks must not race on the same watch.
        async with self._watch_locks[watch_id]:
            return await self._poll_watch(watch_id, force)

    async def _poll_watch(self, watch_id: int, force: bool = False) -> PollResult:
        with Session(db.engine) as s:
            w = s.get(Watch, watch_id)
            if w is None:
                return PollResult(watch_id, ok=False, skipped="watch not found")
            if not w.active and not force:
                return PollResult(watch_id, ok=False, skipped="watch paused")
            source = w.source
            spec = spec_for(w)
            city_name = w.city_name
            user_id = w.user_id
            owner = s.get(User, w.user_id)
            owner_email = owner.email if owner else None
            h = s.get(SourceHealth, source)
            backoff_until = h.backoff_until if h else None

        adapter = get_adapter(source)
        if adapter is None:
            return self._mark_watch(watch_id, PollResult(watch_id, ok=False,
                                                         error=f"unknown source {source!r}"))
        if not force and backoff_until and backoff_until > now_ist():
            msg = f"{source} is backing off until {backoff_until:%H:%M:%S}"
            return self._mark_watch(watch_id, PollResult(watch_id, ok=False, skipped=msg, error=msg))

        async with self._source_locks[source]:
            # A queued poll may have waited behind another movie's request. Honor
            # pauses, completed watches and newly imposed backoff before fetching.
            with Session(db.engine) as s:
                queued_watch = s.get(Watch, watch_id)
                if queued_watch is None:
                    return PollResult(watch_id, ok=False, skipped="watch not found")
                spec = spec_for(queued_watch)
                if not force:
                    if not queued_watch.active:
                        return PollResult(watch_id, ok=False, skipped="watch paused")
                    h = s.get(SourceHealth, source)
                    if h and h.backoff_until and h.backoff_until > now_ist():
                        return PollResult(watch_id, ok=False, skipped="source is backing off")
            try:
                snap = await adapter.fetch_shows(spec)
            except SourceError as e:
                await self._record_failure(source, e)
                return self._mark_watch(watch_id, PollResult(watch_id, ok=False, error=str(e)))
            except Exception as e:  # noqa: BLE001
                log.exception("poll failed for watch %s", watch_id)
                err = SourceError(f"{e.__class__.__name__}: {e}")
                await self._record_failure(source, err)
                return self._mark_watch(watch_id, PollResult(watch_id, ok=False, error=str(err)))

        self._record_success(source)
        if snap.venue_screens:
            with Session(db.engine) as s:
                for vid, (vname, screens) in snap.venue_screens.items():
                    record_screens(s, source, vid, vname, screens)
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
                ev = ShowEvent(
                    dedupe_key=key, user_id=user_id, watch_id=watch_id, kind=d.kind, source=source,
                    city_code=spec.city_code, movie_id=d.movie_id, movie_name=d.movie_name,
                    venue_id=sh.venue_id if sh else None, venue_name=sh.venue_name if sh else None,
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
            await send_and_log("digest", render_digest(result.new_events, [owner_email], city_name,
                                                       already=result.baseline),
                               [e.id for e in result.new_events], user_id=user_id)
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
            for uid, addr in people.items():
                await send_and_log("degraded", render_degraded(source, str(err), max(1, delay // 60),
                                                               [addr]), user_id=uid)
            admin = settings.alert_email_to.strip()
            if admin and admin.lower() not in {a.lower() for a in people.values()}:
                await send_and_log("degraded", render_degraded(source, str(err), max(1, delay // 60),
                                                               [admin]))


poller = Poller()
