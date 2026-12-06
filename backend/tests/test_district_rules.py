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


def test_other_sources_keep_optional_filters():
    w = WatchCreate(source="bookmyshow", city_code="MUMBAI", movie_query="Dune")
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
