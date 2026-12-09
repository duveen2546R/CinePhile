"""Premium seat-release alerts.

A theatre sometimes holds back whole rows of a show and releases them later. A seat watch
follows ONE exact show (movie + theatre + screen + time, i.e. one District session) and
emails its owner when a held-back row opens up.

How a check works, every ~15 seconds per followed show:

1. Cheap: read the show's free/total seats per class from the dated theatre page (the same
   page the ticket watches read, cached for 10 s, so usually no extra request).
2. Only if free seats in a class jump by `seat_release_min_seats` (or a class gets bigger),
   read the seat map (District's booking service: one short-lived checkout session per
   read), at most once per show every `seat_map_min_interval_seconds`, at most
   `seat_map_daily_cap_per_show` a day, and at most `seat_map_hourly_cap` an hour site-wide.
3. Compare rows with the previous map. A row that was held back (>= 80 % taken) and is now
   largely free counts as released, and every follower gets one email per released row.

Observer pattern, as for ticket watches: a SeatSubject is one show; each person's
SeatWatch is a SeatObserver attached to it. One check per show, however many follow it.
"""

from __future__ import annotations

import asyncio
import logging
import time as clock
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from typing import Optional

from sqlalchemy.orm import object_session
from sqlmodel import Session, select

from . import db
from .config import settings
from .models import SeatSnapshot, SeatWatch, User
from .notify.bus import bus
from .sources import get_adapter
from .sources.base import SourceError
from .timeutil import now_ist

log = logging.getLogger("cinephile.seats")

HELD_SHARE = 0.8       # a row this full (taken / total) counts as held back
MIN_ROW_SEATS = 4      # ignore tiny rows (aisle stubs, wheelchair spots)


# --------------------------------------------------------------------------- pure logic


def row_key(r: dict) -> str:
    return f"{r['area']}:{r['row']}"


def held_rows(rows: list[dict]) -> list[dict]:
    """Rows that look held back: at least 80 % taken (a fully sold row looks the same)."""
    return [r for r in rows if r["total"] >= MIN_ROW_SEATS and (r["total"] - r["free"]) >= HELD_SHARE * r["total"]]


def released_rows(previous: list[dict], current: list[dict]) -> list[dict]:
    """Rows that were held back before and are now largely free.

    "Largely free": at least half the row, and at least 3 more free seats than before, so a
    couple of cancellations in a sold-out row don't count."""
    before = {row_key(r): r for r in held_rows(previous)}
    out = []
    for r in current:
        old = before.get(row_key(r))
        if old and r["free"] >= max(r["total"] / 2, 1) and r["free"] - old["free"] >= 3:
            out.append(r)
    return out


def counts_jumped(previous: Optional[dict], current: dict, threshold: int) -> bool:
    """True if any seat class got `threshold` more free seats, or more seats in total."""
    if not previous:
        return False
    for code, (free, total) in current.items():
        old = previous.get(code)
        if not old:
            continue
        if free - old[0] >= threshold or total > old[1]:
            return True
    return False


def count_jumps(previous: Optional[dict], current: dict, labels: dict[str, str], threshold: int) -> list[dict]:
    """Seat classes that suddenly got more free seats (or more seats in total), from the
    theatre page's counts: [{area, area_label, before, free, total, gained}]."""
    out = []
    for code, (free, total) in current.items():
        old = (previous or {}).get(code)
        if not old:
            continue
        if free - old[0] >= threshold or total > old[1]:
            out.append({"area": code, "area_label": labels.get(code, code), "before": old[0], "free": free,
                        "total": total, "gained": free - old[0]})
    return out


# A row-level email right after a count-based one is the same release: only the card updates.
SAME_RELEASE = timedelta(minutes=30)


def in_classes(rows: list[dict], classes: list[str]) -> list[dict]:
    """Rows in the chosen seat classes (matched on code or name). If none of the chosen
    classes appear in the seat map (sites name them differently), keep every row."""
    if not classes:
        return rows
    wanted = {c.upper() for c in classes}
    picked = [r for r in rows if r["area"].upper() in wanted or r["area_label"].upper() in wanted]
    return picked or rows


def describe(rows: list[dict]) -> str:
    """'Rows A, B' / 'Row A'."""
    names = [r["row"] for r in rows]
    return ("Row " if len(names) == 1 else "Rows ") + ", ".join(names)


# --------------------------------------------------------------------------- rate limits


class MapBudget:
    """Cap on one ticketing site's seat-map reads per hour, plus a backoff when it refuses."""

    def __init__(self, source: str = "district") -> None:
        self.source = source
        self.calls: deque[float] = deque()
        self.backoff_until = 0.0
        self.failures = 0

    def allows(self) -> bool:
        now = clock.monotonic()
        while self.calls and now - self.calls[0] > 3600:
            self.calls.popleft()
        return now >= self.backoff_until and len(self.calls) < map_limits(self.source)[2]

    def spend(self) -> None:
        self.calls.append(clock.monotonic())

    def failed(self, blocked: bool) -> None:
        self.failures += 1
        delay = min(3600, (120 if blocked else 60) * 2 ** (self.failures - 1))
        self.backoff_until = clock.monotonic() + delay

    def ok(self) -> None:
        self.failures = 0
        self.backoff_until = 0.0


def map_limits(source: str) -> tuple[int, int, int]:
    """(seconds between seat-map reads of one show, reads per show a day, reads an hour) for a site."""
    if source == "bookmyshow":
        return (settings.bms_seat_map_min_interval_seconds, settings.bms_seat_map_daily_cap_per_show,
                settings.bms_seat_map_hourly_cap)
    return (settings.seat_map_min_interval_seconds, settings.seat_map_daily_cap_per_show,
            settings.seat_map_hourly_cap)


def show_allows_map(snap: SeatSnapshot, today: date, now: datetime) -> bool:
    interval, daily, _ = map_limits(snap.source)
    if snap.rows_at and now - snap.rows_at < timedelta(seconds=interval):
        return False
    calls = snap.map_calls if snap.map_calls_day == today else 0
    return calls < daily


def counts_from_rows(rows: list[dict]) -> tuple[dict[str, list[int]], dict[str, str]]:
    """Free/total seats per class, added up from the seat map's rows (for sites whose show
    list has no counts)."""
    counts: dict[str, list[int]] = {}
    labels: dict[str, str] = {}
    for r in rows:
        c = counts.setdefault(r["area"], [0, 0])
        c[0] += r["free"]
        c[1] += r["total"]
        labels.setdefault(r["area"], r["area_label"])
    return counts, labels


# --------------------------------------------------------------------------- observer pattern


@dataclass
class SeatObserver:
    """One person's seat watch on a show."""

    watch_id: int

    def update(self, s: Session, show_rows: Optional[list[dict]], released: list[dict],
               count_jumps: list[dict] = (), error: Optional[str] = None) -> Optional[dict]:
        """Refresh the card and work out what to email. Returns the email to send, if any.

        `count_jumps` are seat classes that suddenly got free seats while the seat map couldn't
        be read: they're alerted on their own (no row letters) so no release is missed."""
        w = s.get(SeatWatch, self.watch_id)
        if w is None or not w.active:
            return None
        now = now_ist()
        w.last_checked_at = now
        w.last_error = error
        classes = list(w.seat_classes or [])
        wanted = {c.upper() for c in classes}
        mine_counts = [j for j in count_jumps
                       if not wanted or j["area"].upper() in wanted or j["area_label"].upper() in wanted]
        if mine_counts:
            w.released_rows = list(w.released_rows or []) + [
                {**j, "kind": "count", "released_at": now.isoformat()} for j in mine_counts]
        mine_new: list[dict] = []
        if show_rows is not None:
            mine = in_classes(show_rows, list(w.seat_classes or []))
            w.held_rows = [{"area": r["area_label"], "row": r["row"], "free": r["free"], "total": r["total"]}
                           for r in held_rows(mine)]
            already = set(w.alerted_rows or [])
            mine_released = [r for r in in_classes(released, list(w.seat_classes or [])) if row_key(r) not in already]
            if mine_released:
                w.alerted_rows = sorted(already | {row_key(r) for r in mine_released})
                w.released_rows = list(w.released_rows or []) + [
                    {**r, "kind": "row", "released_at": now.isoformat()} for r in mine_released]
                # Already emailed from the seat counts a moment ago? Then just update the card.
                recent = {e["area"].upper() for e in (w.released_rows or []) if e.get("kind") == "count"
                          and e.get("released_at", "") >= (now - SAME_RELEASE).isoformat()} | {
                    e["area_label"].upper() for e in (w.released_rows or []) if e.get("kind") == "count"
                    and e.get("released_at", "") >= (now - SAME_RELEASE).isoformat()}
                mine_new = [r for r in mine_released
                            if r["area"].upper() not in recent and r["area_label"].upper() not in recent]
        s.add(w)
        s.commit()
        s.refresh(w)
        bus.publish("seat_watch", seat_watch_json(w), user_id=w.user_id)
        if not mine_new and not mine_counts:
            return None
        owner = s.get(User, w.user_id)
        return {"watch": seat_watch_json(w), "rows": mine_new, "counts": [] if mine_new else mine_counts,
                "to": owner.email if owner else None, "user_id": w.user_id}


@dataclass
class SeatSubject:
    """One exact show. Checked once; every attached observer is told."""

    source: str
    venue_id: str
    session_id: str
    show_date: date
    observers: dict[int, SeatObserver] = field(default_factory=dict)
    city_code: str = ""  # the theatre's city (BookMyShow's theatre page needs it)

    def attach(self, obs: SeatObserver) -> None:
        self.observers[obs.watch_id] = obs

    def notify(self, s: Session, show_rows: Optional[list[dict]], released: list[dict],
               count_jumps: list[dict] = (), error: Optional[str] = None) -> list[dict]:
        emails = []
        for obs in self.observers.values():
            try:
                mail = obs.update(s, show_rows, released, count_jumps, error)
            except Exception:  # noqa: BLE001 - one watch must not block the others
                log.exception("seat watch %s update failed", obs.watch_id)
                s.rollback()
                continue
            if mail:
                emails.append(mail)
        return emails


def seat_watch_json(w: SeatWatch) -> dict:
    """The card's data, plus `map_read`: whether this show's seat map has ever been read
    (if not, rows can't be known yet and we're watching the seat counts only)."""
    key = (w.source, w.venue_id, w.session_id)
    s = object_session(w)
    if s is not None:
        snap = s.get(SeatSnapshot, key)
    else:
        with Session(db.engine) as fresh:
            snap = fresh.get(SeatSnapshot, key)
    return {**w.model_dump(mode="json"), "map_read": bool(snap and snap.seat_rows is not None)}


def seat_push(mail: dict):
    """The phone alarm for a seat release: 'Rows A, B released: Dune', theatre, time."""
    from .notify.push import Push
    w = mail["watch"]
    when = datetime.fromisoformat(w["show_datetime"])
    if mail["rows"]:
        title = f"{describe(mail['rows'])} released: {w['movie_name']}"
    else:
        gained = sum(int(c.get("gained") or 0) for c in mail["counts"])
        title = f"{gained} seats just opened: {w['movie_name']}"
    message = " · ".join(x for x in (w.get("venue_name"), w.get("screen"), f"{when:%a %d %b, %I:%M %p}") if x)
    return Push(title=title, message=message, url=w.get("booking_url"), tags=("seat", "rotating_light"))


# --------------------------------------------------------------------------- checker


class SeatChecker:
    def __init__(self) -> None:
        self.budgets: dict[str, MapBudget] = {}  # one per ticketing site
        self._show_locks: dict[tuple, asyncio.Lock] = {}

    def budget_for(self, source: str) -> MapBudget:
        return self.budgets.setdefault(source, MapBudget(source))

    @property
    def budget(self) -> MapBudget:
        """District's budget (the only site with seat maps so far)."""
        return self.budget_for("district")

    def subjects(self) -> list[SeatSubject]:
        """Every followed show, with its active watches attached."""
        from .payments import is_premium
        with Session(db.engine) as s:
            rows = s.exec(select(SeatWatch).where(SeatWatch.active == True)).all()  # noqa: E712
            owners = {u.id: u for u in s.exec(select(User).where(
                User.id.in_({w.user_id for w in rows}))).all()} if rows else {}
            live = []
            for w in rows:
                if is_premium(owners.get(w.user_id)):
                    live.append(w)
                    continue
                # Premium ran out: stop the alert, and say why on the card.
                w.active, w.status, w.last_error = False, "stopped", "Premium ended. Renew to follow shows again."
                s.add(w)
                s.commit()
                bus.publish("seat_watch", seat_watch_json(w), user_id=w.user_id)
            rows = live
        by_show: dict[tuple, SeatSubject] = {}
        for w in rows:
            key = (w.source, w.venue_id, w.session_id)
            subj = by_show.setdefault(key, SeatSubject(w.source, w.venue_id, w.session_id, w.show_datetime.date(),
                                                       city_code=w.city_code or ""))
            subj.attach(SeatObserver(w.id))
        return list(by_show.values())

    def covered_by_ticket_checks(self) -> set[tuple[str, str, date]]:
        """(site, theatre, date) already checked by a ticket watch's theatre + date check. Those
        notify their seat alerts themselves, so the seat timer leaves them alone."""
        from .models import Watch
        from .scheduler import spec_for, subject_key, theatre_day_of
        covered: set[tuple[str, str, date]] = set()
        with Session(db.engine) as s:
            for w in s.exec(select(Watch).where(Watch.active == True)).all():  # noqa: E712
                td = theatre_day_of(subject_key(w.source, spec_for(w)))
                if td:
                    covered |= {(w.source, v, td[0]) for v in td[1]}
        return covered

    async def check_for(self, source: str, venue_id: str, day: date) -> int:
        """Check the seat alerts for shows at one theatre on one date (called by the theatre +
        date check that just read that page)."""
        if not settings.enable_seat_alerts:
            return 0
        n = 0
        for subj in self.subjects():
            if (subj.source, subj.venue_id, subj.show_date) == (source, venue_id, day):
                await self.check(subj)
                n += 1
        return n

    async def run(self) -> int:
        """Scheduled job: check every followed show that no ticket watch's check covers."""
        if not settings.enable_seat_alerts:
            return 0
        covered = self.covered_by_ticket_checks()
        n = 0
        for subj in self.subjects():
            if (subj.source, subj.venue_id, subj.show_date) in covered:
                continue
            try:
                await self.check(subj)
                n += 1
            except Exception:  # noqa: BLE001
                log.exception("seat check failed for %s/%s", subj.venue_id, subj.session_id)
        return n

    async def check(self, subj: SeatSubject, force_map: bool = False) -> None:
        """One check of one show. Checks of the same show never overlap (the timer and a new
        follower's first check could otherwise both save its first seat snapshot)."""
        key = (subj.source, subj.venue_id, subj.session_id)
        async with self._show_locks.setdefault(key, asyncio.Lock()):
            await self._check(subj, force_map)

    async def _check(self, subj: SeatSubject, force_map: bool = False) -> None:
        from .notify.email import render_seat_count_release, render_seat_release
        from .notify.service import Mail, send_many

        adapter = get_adapter(subj.source)
        if adapter is None or not hasattr(adapter, "cinema_sessions"):
            return
        budget = self.budget_for(subj.source)
        # The site's pause is shared with the ticket checks: while it's refusing requests, seat
        # checks wait too, and their failures and successes count towards the same pause.
        from .scheduler import poller
        until = poller._backing_off(subj.source)
        if until:
            self._mark(subj, error=f"{adapter.label} is refusing requests for now. Checks resume at {until:%H:%M}.")
            return
        try:
            shows = await adapter.cinema_sessions(subj.venue_id, subj.show_date, city=subj.city_code or None)
        except SourceError as e:
            await poller._record_failure(subj.source, e)
            self._mark(subj, error=f"Couldn't reach {adapter.label}: {e}")
            return
        poller._record_success(subj.source)
        from .theatres import record_from_shows
        with Session(db.engine) as s:  # the theatre's screens that day, for the watch form
            record_from_shows(s, subj.source, shows)
        show = next((x for x in shows if x.session_id == subj.session_id), None)
        now = now_ist()
        if show is None:
            # Gone from the theatre's list: cancelled, moved, or booking closed.
            self._end(subj, "ended" if subj.show_date < now.date() else "show_gone")
            return
        if show.show_datetime <= now:
            self._end(subj, "ended")
            return

        # BookMyShow: no counts on the show list, so they come from the seat map, read on a timer.
        from_map = bool(getattr(adapter, "counts_from_map", False))
        counts = {a.code: [a.avail, a.total] for a in show.areas}
        labels = {a.code: a.label for a in show.areas}
        with Session(db.engine) as s:
            snap = s.get(SeatSnapshot, (subj.source, subj.venue_id, subj.session_id))
            if snap is None:
                snap = SeatSnapshot(source=subj.source, venue_id=subj.venue_id, session_id=subj.session_id,
                                    show_datetime=show.show_datetime)
            if from_map:
                jumps = []
            else:
                jumps = count_jumps(snap.counts, counts, labels, settings.seat_release_min_seats)
                if jumps:
                    snap.map_pending = True
                snap.counts, snap.counts_at = counts, now
            need_map = force_map or snap.seat_rows is None or snap.map_pending or from_map
            today = now.date()
            map_rows: Optional[list[dict]] = None
            released: list[dict] = []
            map_read, map_error = False, None
            if need_map and show_allows_map(snap, today, now) and budget.allows():
                budget.spend()
                try:
                    rows = [asdict(r) for r in await adapter.seat_map(show)]
                except SourceError as e:
                    budget.failed(e.blocked)
                    rows, map_error = None, "Couldn't read the seat map right now. Retrying."
            else:
                rows = None
            if rows is not None:
                map_read = True
                budget.ok()
                previous = snap.seat_rows
                if snap.map_calls_day != today:
                    snap.map_calls_day, snap.map_calls = today, 0
                snap.map_calls += 1
                snap.seat_rows, snap.rows_at, snap.map_pending = rows, now, False
                map_rows = rows
                if from_map:
                    snap.counts, snap.counts_at = counts_from_rows(rows)[0], now
                if previous is not None:
                    released = released_rows(previous, rows)
            s.add(snap)
            s.commit()
            # Seats jumped but the seat map couldn't be read (refused, limits reached, or a show
            # with no seat map): alert from the counts now rather than miss the release.
            fallback = jumps if jumps and not map_read else []
            emails = subj.notify(s, map_rows if map_rows is not None else snap.seat_rows, released,
                                 fallback, map_error)

        # Every follower's email at the same time (capped), not one after another.
        await send_many([
            Mail("seat_release", render_seat_release(m["watch"], m["rows"], [m["to"]]) if m["rows"]
                 else render_seat_count_release(m["watch"], m["counts"], [m["to"]]), user_id=m["user_id"],
                 push=seat_push(m))
            for m in emails if m["to"]])

    def _mark(self, subj: SeatSubject, error: Optional[str] = None) -> None:
        with Session(db.engine) as s:
            for wid in subj.observers:
                w = s.get(SeatWatch, wid)
                if w is None:
                    continue
                w.last_checked_at, w.last_error = now_ist(), error
                s.add(w)
                s.commit()
                bus.publish("seat_watch", seat_watch_json(w), user_id=w.user_id)

    def _end(self, subj: SeatSubject, status: str) -> None:
        with Session(db.engine) as s:
            for wid in subj.observers:
                w = s.get(SeatWatch, wid)
                if w is None:
                    continue
                w.active, w.status, w.last_checked_at = False, status, now_ist()
                s.add(w)
                s.commit()
                bus.publish("seat_watch", seat_watch_json(w), user_id=w.user_id)


seat_checker = SeatChecker()
