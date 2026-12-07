"""Watch-form lists come from the database; the site is only asked once, then every 12 h."""

import asyncio
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlmodel import Session

from app import db
from app.lists import refresh_stale
from app.main import app
from app.models import SourceList
from app.sources.base import SourceError


def _client():
    c = TestClient(app)
    c.__enter__()
    c.post("/api/auth/register", json={"name": "Asha", "email": "asha@example.com", "password": "popcorn-2026"})
    return c


def test_lists_are_downloaded_once_then_read_from_the_database(fake, sender, monkeypatch):
    calls = {"cities": 0, "movies": 0, "venues": 0}
    for kind, method in (("cities", "list_cities"), ("venues", "list_venues")):
        real = getattr(fake, method)

        async def counted(*a, _real=real, _kind=kind, **k):
            calls[_kind] += 1
            return await _real(*a, **k)
        monkeypatch.setattr(fake, method, counted)
    real_movies = fake.list_movies

    async def movies(*a, **k):
        calls["movies"] += 1
        return await real_movies(*a, **k)
    monkeypatch.setattr(fake, "list_movies", movies)

    c = _client()
    try:
        for _ in range(3):
            assert c.get("/api/sources/fake/cities").status_code == 200
            ml = c.get("/api/sources/fake/movie-list?city=MUMBAI").json()
            assert ml["movies"] and ml["updated_at"]
            assert c.get("/api/sources/fake/venues?city=MUMBAI").json()
            assert c.get("/api/sources/fake/movies?city=MUMBAI&q=dune").json()[0]["id"] == "FAKE-DUNE3"
        assert calls == {"cities": 1, "movies": 1, "venues": 1}   # only the first time
        c.get("/api/sources/fake/movie-list?city=MUMBAI&refresh=true")   # "Refresh now"
        assert calls["movies"] == 2
        with Session(db.engine) as s:
            assert s.get(SourceList, ("fake", "movies", "MUMBAI")).items
    finally:
        c.__exit__(None, None, None)


def test_only_lists_older_than_12_hours_are_refreshed(fake, sender, monkeypatch):
    c = _client()
    try:
        c.get("/api/sources/fake/movie-list?city=MUMBAI")
        c.get("/api/sources/fake/venues?city=MUMBAI")
    finally:
        c.__exit__(None, None, None)
    assert asyncio.run(refresh_stale(db.engine, {"fake": fake})) == 0      # all fresh
    with Session(db.engine) as s:
        row = s.get(SourceList, ("fake", "movies", "MUMBAI"))
        old = row.fetched_at - timedelta(hours=13)
        row.fetched_at = old
        s.add(row)
        s.commit()
    assert asyncio.run(refresh_stale(db.engine, {"fake": fake})) == 1      # just the old one
    with Session(db.engine) as s:
        assert s.get(SourceList, ("fake", "movies", "MUMBAI")).fetched_at > old


def test_a_failed_refresh_keeps_the_stored_list(fake, sender, monkeypatch):
    c = _client()
    try:
        first = c.get("/api/sources/fake/movie-list?city=MUMBAI").json()

        async def down(*a, **k):
            raise SourceError("HTTP 503")
        monkeypatch.setattr(fake, "list_movies", down)
        again = c.get("/api/sources/fake/movie-list?city=MUMBAI&refresh=true")
        assert again.status_code == 200 and again.json()["movies"] == first["movies"]
        assert c.get("/api/sources/fake/movie-list?city=PUNE").status_code == 502   # nothing stored
    finally:
        c.__exit__(None, None, None)


def test_movie_lists_saved_before_posters_are_downloaded_again(fake, sender):
    with Session(db.engine) as s:
        s.add(SourceList(source="fake", kind="movies", key="MUMBAI",
                         items=[{"id": "OLD", "name": "Old format", "status": "bookable"}]))
        s.commit()
    c = _client()
    try:
        movies = c.get("/api/sources/fake/movie-list?city=MUMBAI").json()["movies"]
        assert movies and all("poster" in m for m in movies) and "OLD" not in [m["id"] for m in movies]
        again = c.get("/api/sources/fake/movie-list?city=MUMBAI").json()["movies"]
        assert again == movies   # now stored in the new format: served from the database
    finally:
        c.__exit__(None, None, None)
