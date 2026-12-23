"""Keep the hosted app awake from outside: Supabase requests its health page every 5 minutes.

    python scripts/wake_job.py https://<your-service>.onrender.com   # create or update the job
    python scripts/wake_job.py --status                              # the job and its last replies
    python scripts/wake_job.py --remove

A free Render instance sleeps after ~15 minutes without visitors and may be restarted at any
time. The app's own keep-alive stops with the app, so it can't wake it again; only a request
from outside can. This schedules one inside your Supabase database (pg_cron + pg_net).

Use the address of the backend service itself. Uses DATABASE_URL from .env, like the app.
"""

from __future__ import annotations

import sys
from pathlib import Path
from urllib.parse import urlsplit

import psycopg
from psycopg import sql

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import settings  # noqa: E402
from app.db import is_postgres, normalize_url, password_missing  # noqa: E402

JOB = "cinephile-wake"
SCHEDULE = "*/5 * * * *"
TIMEOUT_MS = 90_000  # waking a sleeping instance takes about a minute


def health_url(address: str) -> str:
    """The health page of a service address; ValueError unless it's a plain https address."""
    p = urlsplit(address.strip())
    if p.scheme != "https" or not p.hostname or p.username or p.query or p.fragment:
        raise ValueError("Give the service's https address, e.g. https://my-app.onrender.com")
    if p.path.rstrip("/") not in ("", "/api/health"):
        raise ValueError("Give only the service's address, without a page path")
    return f"https://{p.netloc}/api/health"


def ping_command(url: str) -> str:
    """The SQL the job runs, with the address safely quoted."""
    return sql.SQL("select net.http_get(url := {}, timeout_milliseconds := {})").format(
        sql.Literal(url), sql.Literal(TIMEOUT_MS)).as_string(None)


def install(conn, url: str) -> None:
    with conn.transaction():
        conn.execute("create extension if not exists pg_cron with schema pg_catalog")
        conn.execute("create extension if not exists pg_net with schema extensions")
        # Scheduling an existing name replaces that job, so running this again is safe.
        conn.execute("select cron.schedule(%s, %s, %s)", (JOB, SCHEDULE, ping_command(url)))


def _installed(conn) -> bool:
    return conn.execute("select to_regclass('cron.job') is not null").fetchone()[0]


def remove(conn) -> bool:
    if not _installed(conn):
        return False
    return bool(conn.execute("select cron.unschedule(jobid) from cron.job where jobname = %s", (JOB,)).fetchall())


def status(conn) -> int:
    job = _installed(conn) and conn.execute(
        "select schedule, active, command from cron.job where jobname = %s", (JOB,)).fetchone()
    if not job:
        print("No wake-up job is set up.")
        return 1
    print(f"Job {JOB}: {job[0]}, {'active' if job[1] else 'PAUSED'}\n  {job[2]}")
    print("Last replies (Supabase keeps them for 6 hours):")
    rows = conn.execute("select created, status_code, timed_out, error_msg from net._http_response "
                        "order by created desc limit 5").fetchall()
    for created, code, timed_out, error in rows:
        print(f"  {created:%d %b %H:%M:%S %Z}  {f'HTTP {code}' if code else error or ('timed out' if timed_out else '?')}")
    if not rows:
        print("  none yet; the first arrives within 5 minutes")
    return 0


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] in ("-h", "--help") or (
            argv[0].startswith("-") and argv[0] not in ("--status", "--remove")):
        print(__doc__)
        return 2
    url = None
    if not argv[0].startswith("-"):
        try:
            url = health_url(argv[0])
        except ValueError as e:
            print(e)
            return 2
    database = settings.database_url
    if password_missing(database) or not is_postgres(normalize_url(database)):
        print("DATABASE_URL in .env must be your Supabase connection string.")
        return 2
    try:
        with psycopg.connect(normalize_url(database).replace("postgresql+psycopg://", "postgresql://", 1),
                             autocommit=True, connect_timeout=15, prepare_threshold=None) as conn:
            if url:
                install(conn, url)
                print(f"Supabase now requests {url} every 5 minutes.")
                return 0
            if argv[0] == "--remove":
                print("Wake-up job removed." if remove(conn) else "No wake-up job is set up.")
                return 0
            return status(conn)
    except psycopg.Error as e:
        print(f"Failed: {str(e).strip()}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
