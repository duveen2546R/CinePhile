"""All times in the app are Indian Standard Time, stored as naive datetimes."""

from datetime import datetime
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def now_ist() -> datetime:
    """Current IST wall-clock time, without tzinfo (what SQLite stores)."""
    return datetime.now(IST).replace(tzinfo=None, microsecond=0)


def fmt_ist(dt: datetime) -> str:
    """Human format used in emails, e.g. 'Sat 06 Dec 2026, 07:30 PM'."""
    return dt.strftime("%a %d %b %Y, %I:%M %p")
