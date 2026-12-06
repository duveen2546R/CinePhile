"""Screens remembered per theatre."""

from sqlmodel import Session

from app import db
from app.theatres import known_screens, record_screens


def test_screens_accumulate_across_checks():
    with Session(db.engine) as s:
        record_screens(s, "district", "333", "Big Screens", [
            {"name": "AUDI 5", "formats": ["IMAX 2D"]}, {"name": "audi  10", "formats": ["2D"]}])
        # a later day: AUDI 5 plays 3D too, AUDI 2 appears, AUDI 10 is idle
        record_screens(s, "district", "333", "Big Screens", [
            {"name": "AUDI 5", "formats": ["IMAX 3D"]}, {"name": "AUDI 2", "formats": ["2D"]}])
        record_screens(s, "district", "444", "Other", [{"name": "AUDI 1", "formats": ["2D"]}])
        got = known_screens(s, "district", ["333"])
    assert [(x["name"], x["formats"]) for x in got] == [
        ("AUDI 2", ["2D"]), ("AUDI 5", ["IMAX 2D", "IMAX 3D"]), ("AUDI 10", ["2D"])]
    assert all(x["venue_id"] == "333" for x in got)


def test_nothing_to_record_is_harmless():
    with Session(db.engine) as s:
        record_screens(s, "district", "333", None, [])
        assert known_screens(s, "district", ["333"]) == []
        assert known_screens(s, "district", []) == []


def test_premium_label_is_stored_and_kept():
    with Session(db.engine) as s:
        record_screens(s, "district", "555", "INOX", [{"name": "SCREEN 1", "label": "BIGPIX", "formats": ["2D"]}])
        # a later page without the label must not erase it
        record_screens(s, "district", "555", "INOX", [{"name": "SCREEN 1", "label": None, "formats": ["3D"]}])
        got = known_screens(s, "district", ["555"])
    assert [(x["name"], x["label"], x["formats"]) for x in got] == [("SCREEN 1", "BIGPIX", ["2D", "3D"])]
