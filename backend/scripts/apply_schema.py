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
            for f in files:
                print(f"Applying {f.name} …")
                try:
                    conn.execute(f.read_text())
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
