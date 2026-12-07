"""City, movie and theatre lists for the watch form, served from the database.

* The form reads a list straight from source_lists: no request to the ticketing site,
  so it is instant even right after a restart.
* A city is stored the first time anyone opens it (one live download, then saved).
* A background job refreshes every stored list older than 12 hours.
* "Refresh now" in the form (refresh=true) downloads it live and saves it again.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict
from datetime import datetime, timedelta

from sqlmodel import Session, select

from .models import SourceList
from .sources.base import SourceError
from .timeutil import now_ist

log = logging.getLogger("cinephile.lists")

REFRESH_AFTER = timedelta(hours=12)
KINDS = ("cities", "movies", "venues")


def _plain(items) -> list[dict]:
    """Dataclasses -> JSON-safe dicts (dates become ISO strings)."""
    return json.loads(json.dumps([asdict(x) for x in items], default=str))


async def download(adapter, kind: str, key: str) -> list[dict]:
    """Fetch one list live from the ticketing site."""
    if kind == "cities":
        return _plain(await adapter.list_cities())
    if kind == "movies":
        _, movies = await adapter.list_movies(key, max_age=0)
        return _plain(movies)
    if kind == "venues":
        return _plain(await adapter.list_venues(key))
    raise ValueError(kind)


def _save(s: Session, source: str, kind: str, key: str, items: list[dict]) -> SourceList:
    row = s.get(SourceList, (source, kind, key)) or SourceList(source=source, kind=kind, key=key)
    row.items, row.fetched_at = items, now_ist()
    s.add(row)
    s.commit()
    s.refresh(row)
    return row


def _outdated(kind: str, items: list[dict]) -> bool:
    """Lists saved before a field was added (movie posters) are downloaded again once."""
    return kind == "movies" and bool(items) and "poster" not in items[0]


async def get_list(s: Session, adapter, source: str, kind: str, key: str = "",
                   refresh: bool = False) -> SourceList:
    """The stored list, or a live download saved for next time. With refresh=True the list
    is downloaded live; if that fails, the stored copy is returned instead of an error."""
    row = s.get(SourceList, (source, kind, key))
    if row is not None and not refresh and not _outdated(kind, row.items):
        return row
    try:
        items = await download(adapter, kind, key)
    except SourceError:
        if row is not None:
            return row
        raise
    if kind == "venues" and not items and row is not None and row.items:
        return row  # a blank page is more likely a hiccup than a city losing every theatre
    return _save(s, source, kind, key, items)


async def refresh_stale(engine, adapters: dict, older_than: timedelta = REFRESH_AFTER) -> int:
    """Re-download every stored list older than `older_than`. Returns how many were refreshed."""
    cutoff = now_ist() - older_than
    with Session(engine) as s:
        due = [(r.source, r.kind, r.key) for r in s.exec(
            select(SourceList).where(SourceList.fetched_at < cutoff)).all()]
    done = 0
    for source, kind, key in due:
        adapter = adapters.get(source)
        if adapter is None:
            continue
        try:
            items = await download(adapter, kind, key)
        except Exception as e:  # noqa: BLE001 - keep the old copy, try again next round
            log.info("list refresh failed for %s/%s/%s: %s", source, kind, key, e)
            continue
        if kind == "venues" and not items:
            continue
        with Session(engine) as s:
            _save(s, source, kind, key, items)
        done += 1
    return done


def iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat()
