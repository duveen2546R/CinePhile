"""Database tables.

Production runs on Supabase Postgres, where the schema comes from
supabase/migrations/*.sql (keep the two in step). Tests use SQLite via create_all.
All timestamps are IST wall-clock time without an offset.
"""

from datetime import date
from typing import Any, Optional

from pydantic import NaiveDatetime
from sqlalchemy import JSON, Column, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from .timeutil import now_ist

# jsonb on Postgres (Supabase), plain JSON on SQLite (tests)
JSONType = JSON().with_variant(JSONB(), "postgresql")
# For nullable JSON columns: Python None must be stored as SQL NULL, not the JSON value
# null. Supabase's checks ("x is null or jsonb_typeof(x) = 'object'") reject JSON null.
NullableJSONType = JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql")


class User(SQLModel, table=True):
    __tablename__ = "users"

    id: Optional[int] = Field(default=None, primary_key=True)
    email: str = Field(index=True, unique=True)  # stored lower-cased
    name: str
    password_hash: str
    premium: bool = False  # manual premium override (scripts/set_premium.py)
    premium_until: Optional[NaiveDatetime] = None  # paid premium (Razorpay), valid until then
    created_at: NaiveDatetime = Field(default_factory=now_ist)


class AuthSession(SQLModel, table=True):
    """A signed-in browser. Only a SHA-256 of the cookie token is stored."""

    __tablename__ = "auth_sessions"

    id: Optional[int] = Field(default=None, primary_key=True)
    token_hash: str = Field(index=True, unique=True)
    user_id: int = Field(index=True, foreign_key="users.id", ondelete="CASCADE")
    created_at: NaiveDatetime = Field(default_factory=now_ist)
    expires_at: NaiveDatetime


class PremiumPayment(SQLModel, table=True):
    """One Razorpay order for premium. Paid once its signature (or webhook) checks out."""

    __tablename__ = "premium_payments"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(index=True, foreign_key="users.id", ondelete="CASCADE")
    order_id: str = Field(unique=True)
    payment_id: Optional[str] = None
    amount: int  # paise
    currency: str = "INR"
    days: int
    status: str = "created"  # created / paid / failed
    created_at: NaiveDatetime = Field(default_factory=now_ist)
    paid_at: Optional[NaiveDatetime] = None


class SeatWatch(SQLModel, table=True):
    """Premium: one person following one exact show for released seats (app/seats.py)."""

    __tablename__ = "seat_watches"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(index=True, foreign_key="users.id", ondelete="CASCADE")
    source: str = "district"
    city_code: str
    city_name: Optional[str] = None
    movie_id: str
    movie_name: str
    venue_id: str
    venue_name: str
    session_id: str
    show_datetime: NaiveDatetime
    screen: Optional[str] = None
    screen_label: Optional[str] = None
    format: str
    language: Optional[str] = None
    booking_url: Optional[str] = None
    seat_classes: list[str] = Field(default_factory=list, sa_column=Column(JSONType, nullable=False))
    active: bool = True
    status: str = "watching"  # watching / show_gone / ended / stopped
    held_rows: list[dict[str, Any]] = Field(default_factory=list, sa_column=Column(JSONType, nullable=False))
    alerted_rows: list[str] = Field(default_factory=list, sa_column=Column(JSONType, nullable=False))
    # each released row with when it opened, for the Openings feed
    released_rows: list[dict[str, Any]] = Field(default_factory=list, sa_column=Column(JSONType, nullable=False))
    last_checked_at: Optional[NaiveDatetime] = None
    last_error: Optional[str] = None
    created_at: NaiveDatetime = Field(default_factory=now_ist)


class SeatSnapshot(SQLModel, table=True):
    """The latest seat picture of one show, shared by everyone following it."""

    __tablename__ = "seat_snapshots"

    source: str = Field(primary_key=True)
    venue_id: str = Field(primary_key=True)
    session_id: str = Field(primary_key=True)
    show_datetime: NaiveDatetime
    counts: Optional[dict[str, list[int]]] = Field(default=None, sa_column=Column(NullableJSONType, nullable=True))
    counts_at: Optional[NaiveDatetime] = None
    seat_rows: Optional[list[dict[str, Any]]] = Field(default=None, sa_column=Column(NullableJSONType, nullable=True))
    rows_at: Optional[NaiveDatetime] = None
    map_pending: bool = False
    map_calls_day: Optional[date] = None
    map_calls: int = 0


class PasswordReset(SQLModel, table=True):
    """A "forgot password" link. Only a SHA-256 of the emailed token is stored; single use."""

    __tablename__ = "password_resets"

    id: Optional[int] = Field(default=None, primary_key=True)
    token_hash: str = Field(index=True, unique=True)
    user_id: int = Field(index=True, foreign_key="users.id", ondelete="CASCADE")
    created_at: NaiveDatetime = Field(default_factory=now_ist)
    expires_at: NaiveDatetime
    used_at: Optional[NaiveDatetime] = None


class Watch(SQLModel, table=True):
    __tablename__ = "watches"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(index=True, foreign_key="users.id", ondelete="CASCADE")
    source: str = Field(index=True)
    city_code: str
    city_name: Optional[str] = None
    movie_id: Optional[str] = None  # source's id (e.g. BookMyShow event code ET00...)
    movie_query: str  # what you typed; used for matching if movie_id is unknown
    movie_name: Optional[str] = None
    venue_ids: list[str] = Field(default_factory=list, sa_column=Column(JSONType, nullable=False))
    formats: list[str] = Field(default_factory=list, sa_column=Column(JSONType, nullable=False))
    language: Optional[str] = None
    # "<theatre id>:<screen name>" entries; empty = any screen
    screens: list[str] = Field(default_factory=list, sa_column=Column(JSONType, nullable=False, server_default="[]"))
    date_from: Optional[date] = None
    date_to: Optional[date] = None
    poll_seconds: Optional[int] = None  # override of the global default
    active: bool = True
    created_at: NaiveDatetime = Field(default_factory=now_ist)

    # Status, updated by the poller
    last_polled_at: Optional[NaiveDatetime] = None
    # this watch's status: bookable / open_at_theatre / likely_at_theatre / dates_open / not_open_yet / coming_soon / not_listed
    last_movie_status: Optional[str] = None
    last_show_count: Optional[int] = None
    last_error: Optional[str] = None


class Snapshot(SQLModel, table=True):
    __tablename__ = "snapshots"

    id: Optional[int] = Field(default=None, primary_key=True)
    watch_id: int = Field(index=True, foreign_key="watches.id", ondelete="CASCADE")
    polled_at: NaiveDatetime = Field(default_factory=now_ist)
    movie_status: str
    show_keys: list[str] = Field(default_factory=list, sa_column=Column(JSONType, nullable=False))
    # dates on sale in the city (ISO strings); null for snapshots taken before this was recorded
    open_dates: Optional[list[str]] = Field(default=None, sa_column=Column(NullableJSONType, nullable=True))
    # {theatre id: [ISO dates on sale there]} for watched theatres playing the movie; null = not checked
    venue_open_dates: Optional[dict[str, list[str]]] = Field(default=None, sa_column=Column(NullableJSONType, nullable=True))
    # {theatre id: [ISO dates]} for watched theatres not confirmed to play the movie
    venue_likely_dates: Optional[dict[str, list[str]]] = Field(default=None, sa_column=Column(NullableJSONType, nullable=True))
    shows: list[dict[str, Any]] = Field(default_factory=list, sa_column=Column(JSONType, nullable=False))


class ShowEvent(SQLModel, table=True):
    __tablename__ = "show_events"
    __table_args__ = (UniqueConstraint("dedupe_key"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    dedupe_key: str  # starts with "u<user_id>|" so each person gets their own alerts
    user_id: int = Field(index=True, foreign_key="users.id", ondelete="CASCADE")
    # kept after the watch is deleted, so the alert history stays
    watch_id: Optional[int] = Field(default=None, index=True, foreign_key="watches.id",
                                    ondelete="SET NULL")
    kind: str  # booking_opened / new_show
    source: str
    city_code: str
    movie_id: Optional[str] = None
    movie_name: str
    venue_id: Optional[str] = None
    venue_name: Optional[str] = None
    show_datetime: Optional[NaiveDatetime] = None
    format: Optional[str] = None
    language: Optional[str] = None
    booking_url: Optional[str] = None
    confidence: Optional[str] = None  # booking_opened: confirmed / likely
    detected_at: NaiveDatetime = Field(default_factory=now_ist, index=True)


class SourceList(SQLModel, table=True):
    """A site's city / movie / theatre list for the watch form (see app/lists.py)."""

    __tablename__ = "source_lists"

    source: str = Field(primary_key=True)
    kind: str = Field(primary_key=True)  # cities / movies / venues
    key: str = Field(primary_key=True)   # city code; "" for the city list
    items: list[dict[str, Any]] = Field(default_factory=list, sa_column=Column(JSONType, nullable=False))
    fetched_at: NaiveDatetime = Field(default_factory=now_ist)


class TheatreDayMovies(SQLModel, table=True):
    """Movies seen at one theatre on one date so far (to spot newly opened ones)."""

    __tablename__ = "theatre_day_movies"

    source: str = Field(primary_key=True)
    venue_id: str = Field(primary_key=True)
    day: date = Field(primary_key=True)
    movie_ids: list[str] = Field(default_factory=list, sa_column=Column(JSONType, nullable=False))
    checked_at: NaiveDatetime = Field(default_factory=now_ist)


class TheatreOpening(SQLModel, table=True):
    """Premium: a movie whose shows newly appeared at a checked theatre on a date."""

    __tablename__ = "theatre_openings"

    source: str = Field(primary_key=True)
    venue_id: str = Field(primary_key=True)
    day: date = Field(primary_key=True)
    movie_id: str = Field(primary_key=True)
    movie_name: str
    venue_name: Optional[str] = None
    shows: list[dict[str, Any]] = Field(default_factory=list, sa_column=Column(JSONType, nullable=False))
    booking_url: Optional[str] = None
    found_at: NaiveDatetime = Field(default_factory=now_ist)


class TheatreScreen(SQLModel, table=True):
    """A screen seen at a theatre, remembered across checks (see app/theatres.py)."""

    __tablename__ = "theatre_screens"

    source: str = Field(primary_key=True)
    venue_id: str = Field(primary_key=True)
    screen: str = Field(primary_key=True)  # normalised, e.g. "AUDI 5"
    label: Optional[str] = None  # premium name, e.g. "BIGPIX"; null = ordinary screen
    venue_name: Optional[str] = None
    formats: list[str] = Field(default_factory=list, sa_column=Column(JSONType, nullable=False))
    first_seen: NaiveDatetime = Field(default_factory=now_ist)
    last_seen: NaiveDatetime = Field(default_factory=now_ist)


class TheatreRead(SQLModel, table=True):
    """When a theatre's screens were last read in full for the watch form (see app/theatres.py)."""

    __tablename__ = "theatre_reads"

    source: str = Field(primary_key=True)
    venue_id: str = Field(primary_key=True)
    venue_name: Optional[str] = None
    languages: list[str] = Field(default_factory=list, sa_column=Column(JSONType, nullable=False))
    read_at: NaiveDatetime = Field(default_factory=now_ist)


class PhoneAlarm(SQLModel, table=True):
    """An account's private ntfy topic for urgent phone alarms (see app/notify/push.py)."""

    __tablename__ = "phone_alarms"

    user_id: int = Field(primary_key=True, foreign_key="users.id")
    topic: str = Field(unique=True)
    enabled: bool = True
    created_at: NaiveDatetime = Field(default_factory=now_ist)


class NotificationLog(SQLModel, table=True):
    __tablename__ = "notification_logs"

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: Optional[int] = Field(default=None, index=True, foreign_key="users.id",
                                   ondelete="CASCADE")
    channel: str = "email"
    kind: str  # digest / degraded / test / welcome
    subject: str
    event_ids: list[int] = Field(default_factory=list, sa_column=Column(JSONType, nullable=False))
    sent_at: NaiveDatetime = Field(default_factory=now_ist)
    status: str  # sent / failed / skipped
    error: Optional[str] = None


class SourceHealth(SQLModel, table=True):
    __tablename__ = "source_health"

    source: str = Field(primary_key=True)
    last_ok_at: Optional[NaiveDatetime] = None
    last_error: Optional[str] = None
    last_error_at: Optional[NaiveDatetime] = None
    consecutive_failures: int = 0
    backoff_until: Optional[NaiveDatetime] = None
    degraded: bool = False
    degraded_notified: bool = False
