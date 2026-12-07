"""Database connection: Supabase Postgres in normal use, SQLite as a local fallback and in tests."""

from __future__ import annotations

import re
from collections.abc import Iterator
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import inspect
from sqlalchemy.engine import Engine
from sqlmodel import Session, SQLModel, create_engine

from .config import BACKEND_DIR, settings

TABLES = ("users", "auth_sessions", "watches", "snapshots", "show_events",
          "notification_logs", "source_health", "theatre_screens", "password_resets",
          "source_lists", "seat_watches", "seat_snapshots",
          "premium_payments", "theatre_day_movies", "theatre_openings")


# Supabase's own certificate authority (https://supabase.com/docs/guides/platform/ssl-enforcement),
# downloaded from Supabase and checked against the root its pooler presents.
SUPABASE_CA = BACKEND_DIR / "certs" / "prod-ca-2021.crt"


def normalize_url(url: str) -> str:
    """Accept the connection string exactly as Supabase shows it.

    * postgres:// or postgresql://  ->  postgresql+psycopg://  (psycopg 3 driver)
    * Supabase hosts are verified against Supabase's CA (sslmode=verify-full), or
      at least encrypted (sslmode=require) if the CA file is missing. An sslmode
      already in the URL is kept.
    """
    url = url.strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    if url.startswith("postgresql+psycopg://"):
        parts = urlsplit(url)
        query = dict(parse_qsl(parts.query))
        if (parts.hostname or "").endswith((".supabase.co", ".supabase.com")) and "sslmode" not in query:
            if SUPABASE_CA.is_file():
                query["sslmode"] = "verify-full"
                query["sslrootcert"] = str(SUPABASE_CA)
            else:
                query["sslmode"] = "require"
        url = urlunsplit(parts._replace(query=urlencode(query)))
    return url


def is_postgres(url: str) -> bool:
    return url.startswith("postgresql")


_PLACEHOLDER = re.compile(r"\[YOUR[-_A-Z ]*PASSWORD\]", re.I)


def password_missing(url: str) -> bool:
    """True while the Supabase string still says [YOUR-PASSWORD] / [YOUR-DATABASE-PASSWORD]."""
    return bool(_PLACEHOLDER.search(url))


PASSWORD_HELP = (
    "DATABASE_URL in .env still contains the password placeholder. Replace "
    "[YOUR-DATABASE-PASSWORD] (brackets included) with your Supabase database password. "
    "If it contains @ : / # ? or %, URL-encode them (for example @ becomes %40). "
    "Forgot it? Supabase Dashboard -> Project Settings -> Database -> Reset database password."
)


_SENTINEL = "missing-password-placeholder"


def make_engine(url: str) -> Engine:
    # The [brackets] of the placeholder would make the URL unparsable, so swap in a
    # marker; init_db() then stops with PASSWORD_HELP before any connection is tried.
    url = _PLACEHOLDER.sub(_SENTINEL, url)
    url = normalize_url(url)
    if not is_postgres(url):
        return create_engine(url, connect_args={"check_same_thread": False})
    connect_args: dict = {"connect_timeout": 10, "application_name": "cinephile"}
    if urlsplit(url).port == 6543:
        # Supabase's transaction pooler can't keep prepared statements between requests.
        connect_args["prepare_threshold"] = None
    return create_engine(url, pool_pre_ping=True, pool_recycle=300, pool_size=5, max_overflow=5,
                         connect_args=connect_args)


BAD_URL_HELP = (
    "DATABASE_URL in .env can't be read as a URL. If your database password contains "
    "@ : / # ? [ ] or %, URL-encode those characters (for example @ becomes %40)."
)

try:
    engine = make_engine(settings.database_url)
    ENGINE_ERROR: str | None = None
except ValueError:
    engine = make_engine("sqlite://")  # never used: init_db() stops with BAD_URL_HELP
    ENGINE_ERROR = BAD_URL_HELP


def init_db(eng: Engine | None = None) -> None:
    from . import models  # noqa: F401  (register tables)

    if eng is None and ENGINE_ERROR:
        raise RuntimeError(ENGINE_ERROR)
    eng = eng or engine
    if eng.dialect.name == "postgresql" and eng.url.password == _SENTINEL:
        raise RuntimeError(PASSWORD_HELP)
    insp = inspect(eng)
    if eng.dialect.name == "postgresql":
        # On Supabase the schema comes from supabase/migrations, not from the app.
        missing = [t for t in TABLES if not insp.has_table(t, schema="public")]
        if missing:
            raise RuntimeError(
                f"The Supabase database is missing tables: {', '.join(missing)}. "
                "Create them with `make db-schema`, or run "
                "supabase/migrations/20261205000000_initial_schema.sql in the Supabase SQL Editor."
            )
        return
    if insp.has_table("watch"):  # table name used before accounts and Supabase
        raise RuntimeError(
            "The database was created by an older Cinephile. "
            f"Delete it and restart: {settings.database_url.removeprefix('sqlite:///')}"
        )
    SQLModel.metadata.create_all(eng)


def get_session() -> Iterator[Session]:
    with Session(engine) as session:
        yield session
