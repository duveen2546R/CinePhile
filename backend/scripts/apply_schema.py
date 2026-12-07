"""Create (or update) Cinephile's tables in your Supabase Postgres database.

    make db-schema                     # uses DATABASE_URL from .env
    python scripts/apply_schema.py --check   # only report which tables exist

Runs every file in supabase/migrations in name order. Each file is idempotent
("create ... if not exists"), so running this again is safe.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from urllib.parse import urlsplit

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import ROOT_DIR, settings  # noqa: E402
from app.db import PASSWORD_HELP, TABLES, is_postgres, normalize_url, password_missing  # noqa: E402

MIGRATIONS = ROOT_DIR / "supabase" / "migrations"


def libpq_url(url: str) -> str:
    return normalize_url(url).replace("postgresql+psycopg://", "postgresql://", 1)


def where(url: str) -> str:
    p = urlsplit(url)
    return f"{p.username}@{p.hostname}:{p.port or 5432}{p.path}"  # never prints the password


def _applied_migrations(conn, names: list[str]) -> set[str]:
    """Names of migrations already applied, tracked in public.schema_migrations.

    Databases set up before tracking existed get their history inferred once from what
    the schema already contains, so old migrations are never re-run over newer data.
    """
    exists = conn.execute("select to_regclass('public.schema_migrations') is not null").fetchone()[0]
    if not exists:
        conn.execute(
            "create table public.schema_migrations ("
            " name text primary key,"
            " applied_at timestamp not null default (now() at time zone 'Asia/Kolkata'))"
        )
        conn.execute("alter table public.schema_migrations enable row level security")
        conn.execute("""do $$ declare r text; begin
            foreach r in array array['anon','authenticated'] loop
              if exists (select 1 from pg_roles where rolname = r) then
                execute format('revoke all on table public.schema_migrations from %I', r);
              end if; end loop; end $$""")

        def has_column(table: str, column: str) -> bool:
            return conn.execute(
                "select exists (select 1 from information_schema.columns where table_schema='public' "
                "and table_name=%s and column_name=%s)", (table, column)).fetchone()[0]

        inferred = []
        if conn.execute("select to_regclass('public.watches') is not null").fetchone()[0]:
            markers = {
                "20261205000000_initial_schema.sql": True,
                "20261205010000_watch_status_by_date.sql": has_column("snapshots", "open_dates"),
                "20261206000000_theatre_open_dates.sql": has_column("snapshots", "venue_open_dates"),
                "20261206010000_likely_theatre_dates.sql": has_column("snapshots", "venue_likely_dates"),
                "20261206020000_watch_screens.sql": has_column("watches", "screens"),
                "20261206030000_theatre_screens.sql": conn.execute(
                    "select to_regclass('public.theatre_screens') is not null").fetchone()[0],
                "20261206040000_theatre_screen_labels.sql": has_column("theatre_screens", "label"),
                "20261206050000_password_resets.sql": conn.execute(
                    "select to_regclass('public.password_resets') is not null").fetchone()[0],
                "20261206060000_source_lists.sql": conn.execute(
                    "select to_regclass('public.source_lists') is not null").fetchone()[0],
                "20261207000000_seat_release.sql": conn.execute(
                    "select to_regclass('public.seat_watches') is not null").fetchone()[0],
                "20261207010000_premium_payments.sql": conn.execute(
                    "select to_regclass('public.premium_payments') is not null").fetchone()[0],
                "20261207020000_theatre_openings.sql": has_column("seat_watches", "released_rows"),
            }
            inferred = [n for n in names if markers.get(n)]
        for n in inferred:
            conn.execute("insert into public.schema_migrations (name) values (%s) on conflict do nothing", (n,))
        if inferred:
            print(f"Started tracking migrations; already in the database: {', '.join(inferred)}")
    return {r[0] for r in conn.execute("select name from public.schema_migrations").fetchall()}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="only list which tables exist")
    args = ap.parse_args()

    url = settings.database_url
    if password_missing(url):
        print(PASSWORD_HELP)
        return 2
    try:
        conninfo = libpq_url(url)
        where(conninfo)
    except ValueError:
        print("DATABASE_URL in .env can't be read as a URL. If your password contains "
              "@ : / # ? [ ] or %, URL-encode those characters (for example @ becomes %40).")
        return 2
    if not is_postgres(normalize_url(url)):
        print("DATABASE_URL in .env is not a Postgres connection string.\n"
              "Set it to your Supabase connection string (Dashboard -> Connect).")
        return 2

    print(f"Connecting to {where(conninfo)} …")
    try:
        conn = psycopg.connect(conninfo, autocommit=True, connect_timeout=15, prepare_threshold=None)
    except psycopg.OperationalError as e:
        print(f"Could not connect: {str(e).strip()}")
        print("Check the password, and use the Session pooler string if your network has no IPv6.")
        return 1

    with conn:
        if not args.check:
            files = sorted(MIGRATIONS.glob("*.sql"))
            if not files:
                print(f"No migrations found in {MIGRATIONS}")
                return 1
            applied = _applied_migrations(conn, [f.name for f in files])
            pending = [f for f in files if f.name not in applied]
            if not pending:
                print("Database is up to date; no migrations to apply.")
            for f in pending:
                print(f"Applying {f.name} …")
                try:
                    with conn.transaction():
                        conn.execute(f.read_text().replace("\nbegin;", "\n").replace("\ncommit;", "\n"))
                        conn.execute("insert into public.schema_migrations (name) values (%s)", (f.name,))
                except psycopg.Error as e:
                    print(f"Failed, nothing from this file was applied:\n  {str(e).strip()}")
                    return 1
        rows = conn.execute(
            "select table_name, "
            "  (select relrowsecurity from pg_class c join pg_namespace n on n.oid = c.relnamespace "
            "   where n.nspname = 'public' and c.relname = t.table_name) as rls "
            "from information_schema.tables t where table_schema = 'public' and table_name = any(%s) "
            "order by table_name",
            (list(TABLES),),
        ).fetchall()

    found = {name: rls for name, rls in rows}
    width = max(len(t) for t in TABLES)
    for t in TABLES:
        state = "missing" if t not in found else ("ok, RLS on" if found[t] else "ok, RLS OFF")
        print(f"  {t.ljust(width)}  {state}")
    ok = len(found) == len(TABLES) and all(found.values())
    print("Schema ready." if ok else "Schema incomplete.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
