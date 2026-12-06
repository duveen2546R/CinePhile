from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import inspect
from sqlmodel import SQLModel

from app import db
from app.db import normalize_url


def test_supabase_urls_are_normalised(monkeypatch, tmp_path):
    u = normalize_url("postgresql://postgres.abcd:pw@aws-0-ap-south-1.pooler.supabase.com:5432/postgres")
    assert u.startswith("postgresql+psycopg://postgres.abcd:pw@aws-0-ap-south-1.pooler.supabase.com:5432/")
    q = parse_qs(urlsplit(u).query)
    assert q["sslmode"] == ["verify-full"] and q["sslrootcert"] == [str(db.SUPABASE_CA)]
    assert db.SUPABASE_CA.is_file()
    # without the CA file: still encrypted
    monkeypatch.setattr(db, "SUPABASE_CA", tmp_path / "missing.crt")
    assert normalize_url("postgresql://u:p@x.pooler.supabase.com:6543/postgres").endswith("?sslmode=require")
    monkeypatch.undo()
    assert normalize_url("postgres://u:p@db.abcd.supabase.co:5432/postgres").startswith("postgresql+psycopg://")
    # an explicit sslmode is kept; non-Supabase hosts get nothing added
    assert "sslmode=disable" in normalize_url("postgresql://u@db.x.supabase.co/postgres?sslmode=disable")
    assert normalize_url("postgresql://u@127.0.0.1:5432/x") == "postgresql+psycopg://u@127.0.0.1:5432/x"
    assert normalize_url("sqlite:///x.db") == "sqlite:///x.db"


def test_models_match_the_supabase_schema(fresh_db):
    """The migration and app/models.py must describe the same columns."""
    if fresh_db.dialect.name != "postgresql":
        pytest.skip("set TEST_DATABASE_URL to compare against the real schema")
    insp = inspect(db.engine)
    for name, table in SQLModel.metadata.tables.items():
        in_db = {c["name"]: c for c in insp.get_columns(name, schema="public")}
        assert set(in_db) == set(table.columns.keys()), name
        for col in table.columns:
            assert in_db[col.name]["nullable"] == col.nullable or col.primary_key, f"{name}.{col.name}"


def test_empty_snapshot_dates_are_sql_null():
    """None must reach the database as SQL NULL: Supabase's checks reject JSON null."""
    from sqlalchemy import text
    from sqlmodel import Session

    from app import db
    from app.models import Snapshot, User, Watch

    with Session(db.engine) as s:
        u = User(email="n@example.test", name="N", password_hash="x")
        s.add(u)
        s.commit()
        w = Watch(user_id=u.id, source="fake", city_code="MUMBAI", movie_query="Dune")
        s.add(w)
        s.commit()
        s.add(Snapshot(watch_id=w.id, movie_status="bookable", open_dates=None,
                       venue_open_dates=None, venue_likely_dates=None))
        s.commit()
        row = s.execute(text("select open_dates is null, venue_open_dates is null, venue_likely_dates is null "
                             "from snapshots")).one()
    assert tuple(bool(x) for x in row) == (True, True, True)
