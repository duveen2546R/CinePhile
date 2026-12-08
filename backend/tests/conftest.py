import os
from pathlib import Path

# Tests never touch real services: no scheduler thread, no real email, no real .env values.
os.environ["SCHEDULER_ENABLED"] = "false"
os.environ["DATABASE_URL"] = ""  # never your real Supabase database (see TEST_DATABASE_URL below)
# Your .env is for running the app; tests must not depend on it.
os.environ["COOKIE_SECURE"] = "false"  # the test client talks plain http
os.environ["ALERT_EMAIL_FROM"] = ""
os.environ["ALERT_EMAIL_TO"] = ""
os.environ["KEEPALIVE_URL"] = ""
os.environ["RENDER_EXTERNAL_URL"] = ""
for _k in ("POLL_SECONDS", "POLL_MIN_SECONDS", "POLL_JITTER", "SOURCE_MIN_INTERVAL_SECONDS",
           "MAX_BACKOFF_SECONDS", "FAILURES_BEFORE_DEGRADED", "SESSION_DAYS", "APP_URL"):
    os.environ.pop(_k, None)
os.environ["BREVO_API_KEY"] = ""
os.environ["ENABLE_FAKE_SOURCE"] = "true"

import pytest  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlmodel import create_engine  # noqa: E402

from app import db  # noqa: E402
from app.notify import email as email_mod  # noqa: E402
from app.notify.email import RecordingSender  # noqa: E402
from app.sources import set_adapters  # noqa: E402
from app.sources.fake import FakeAdapter  # noqa: E402


@pytest.fixture(autouse=True)
def reset_login_brake():
    from app import auth
    auth._FAILS.clear()
    yield


@pytest.fixture(autouse=True)
def no_watch_limit(monkeypatch):
    """Tests add many watches per account; test_watch_limit.py switches the limit back on."""
    from app.config import settings
    monkeypatch.setattr(settings, "watches_per_user", 1000)


# Set TEST_DATABASE_URL to a throwaway Postgres database to run the whole suite
# against the real Supabase schema (supabase/migrations). It drops Cinephile's tables
# there, so never point it at your real Supabase project.
TEST_PG = os.environ.get("TEST_DATABASE_URL")
MIGRATIONS = Path(__file__).resolve().parents[2] / "supabase" / "migrations"


@pytest.fixture(scope="session")
def pg_engine():
    if not TEST_PG:
        yield None
        return
    import psycopg

    url = db.normalize_url(TEST_PG)
    with psycopg.connect(url.replace("postgresql+psycopg://", "postgresql://", 1), autocommit=True) as c:
        c.execute("drop table if exists " + ", ".join(f"public.{t}" for t in db.TABLES) + " cascade")
        for f in sorted(MIGRATIONS.glob("*.sql")):
            c.execute(f.read_text())
    engine = db.make_engine(TEST_PG)
    yield engine
    engine.dispose()


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch, pg_engine):
    if pg_engine is not None:
        with pg_engine.begin() as conn:
            conn.execute(text("truncate " + ", ".join(f"public.{t}" for t in db.TABLES)
                              + " restart identity cascade"))
        monkeypatch.setattr(db, "engine", pg_engine)
        db.init_db(pg_engine)
        yield pg_engine
        return
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}",
                           connect_args={"check_same_thread": False})
    monkeypatch.setattr(db, "engine", engine)
    db.init_db(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def sender():
    s = RecordingSender()
    email_mod.set_sender(s)
    yield s
    email_mod.set_sender(None)


@pytest.fixture
def fake():
    f = FakeAdapter()
    set_adapters({"fake": f})
    yield f
    set_adapters({})
