"""District watches: movie, date and theatre are mandatory; language and screens are optional;
format names are dropped (screens replace them)."""

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.main import app
from app.schemas import DISTRICT_MAX_THEATRES, WatchCreate

FULL = {"source": "district", "city_code": "tirupati", "movie_query": "Dune",
        "movie_id": "MV207332", "venue_ids": ["111"], "date_from": "2026-12-20",
        "language": "Telugu"}


def test_complete_district_watch_is_accepted_with_a_single_date():
    w = WatchCreate(**FULL, formats=["IMAX"], screens=["111:AUDI 5"])
    assert w.date_to == w.date_from
    assert w.formats == [] and w.language == "Telugu" and w.screens == ["111:AUDI 5"]


@pytest.mark.parametrize(("missing", "message"), [
    ({"movie_id": None}, "movie"),
    ({"screens": ["999:AUDI 1"]}, "screen"),
    ({"date_from": None}, "date"),
    ({"venue_ids": []}, "theatre"),
    ({"date_to": "2026-12-21"}, "single"),
    ({"venue_ids": [str(i) for i in range(DISTRICT_MAX_THEATRES + 1)]}, "at most"),
])
def test_incomplete_district_watch_is_rejected(missing, message):
    with pytest.raises(ValidationError, match=message):
        WatchCreate(**{**FULL, **missing})


def test_language_is_optional():
    w = WatchCreate(**{**FULL, "language": None})
    assert w.language is None
    assert WatchCreate(**{**FULL, "language": "  "}).language is None


def test_bookmyshow_watches_are_strict_too():
    full = {**FULL, "source": "bookmyshow", "city_code": "HYD", "movie_id": "ET00472260",
            "venue_ids": ["ACAS"], "screens": ["ACAS:SCREEN 1"]}
    w = WatchCreate(**full, formats=["IMAX"])
    assert w.date_to == w.date_from and w.formats == []
    with pytest.raises(ValidationError, match="BookMyShow watches need a ticketing date"):
        WatchCreate(**{**full, "date_from": None})
    with pytest.raises(ValidationError, match="BookMyShow watches need at least one theatre"):
        WatchCreate(**{**full, "venue_ids": [], "screens": []})


def test_old_flexible_bookmyshow_watches_are_grandfathered():
    from app.schemas import is_strict_watch
    from datetime import date
    d1, d2 = date(2026, 12, 20), date(2026, 12, 22)
    assert not is_strict_watch("bookmyshow", "ET00000001", ["A", "B"], d1, d1)
    assert not is_strict_watch("bookmyshow", "ET00000001", ["A"], d1, d2)
    assert not is_strict_watch("bookmyshow", "ET00000001", ["A"], d1, d1, ["IMAX"])
    assert is_strict_watch("bookmyshow", "ET00000001", ["A"], d1, d1)
    assert is_strict_watch("district", None, [], None, None)


def test_other_sources_keep_optional_filters():
    w = WatchCreate(source="fake", city_code="MUMBAI", movie_query="Dune")
    assert w.date_from is None and w.venue_ids == []


def test_api_rejects_district_watch_without_date_or_theatre(fake, sender):
    with TestClient(app) as client:
        client.post("/api/auth/register", json={
            "name": "Asha", "email": "asha@example.com", "password": "popcorn-2026",
        })
        r = client.post("/api/watches", json={**FULL, "venue_ids": []})
        assert r.status_code == 422
        r = client.post("/api/watches", json={k: v for k, v in FULL.items() if k != "date_from"})
        assert r.status_code == 422
