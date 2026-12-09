"""App settings, read from environment variables or a .env file."""

from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
ROOT_DIR = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(ROOT_DIR / ".env", BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Supabase Postgres connection string (Dashboard -> Connect -> Session pooler).
    # Empty = a local SQLite file, handy for trying the app offline.
    database_url: str = f"sqlite:///{BACKEND_DIR / 'cinephile.db'}"

    @field_validator("database_url", mode="before")
    @classmethod
    def _default_db(cls, v):
        return v if v and str(v).strip() else f"sqlite:///{BACKEND_DIR / 'cinephile.db'}"

    # Brevo transactional email API key
    brevo_api_key: str = ""
    # Optional: also copy "a site is not responding" emails to this admin address
    alert_email_to: str = ""
    alert_email_from: str = ""  # an exact sender address verified in Brevo
    alert_email_from_name: str = "Cinephile Alerts"
    # Emails sent at the same time when many people are alerted at once (Brevo copes easily).
    email_parallel: int = 10

    # Polling
    poll_seconds: int = 15  # target interval; requests still share the source throttle
    poll_min_seconds: int = 15
    poll_jitter: float = 0.2  # +/- 20 % random jitter on every interval
    source_min_interval_seconds: float = 4.0  # at most one request every N s per source
    max_backoff_seconds: int = 1800  # 30 min cap on exponential backoff
    failures_before_degraded: int = 3  # generic errors before the source is marked unhealthy

    # BookMyShow's Cloudflare refuses most cloud-server IPs (Render, AWS, GCP) with HTTP 403.
    # Route only BookMyShow requests through this proxy, e.g. http://user:pass@host:port
    # (http, https or socks5). Empty = connect directly, which works from a home network.
    bookmyshow_proxy_url: str = ""
    # BookMyShow is hidden for now. ENABLE_BOOKMYSHOW=true brings it back everywhere.
    enable_bookmyshow: bool = False

    @field_validator("enable_bookmyshow", mode="before")
    @classmethod
    def _blank_is_off(cls, v):
        return False if v is None or (isinstance(v, str) and not v.strip()) else v

    # Premium seat-release alerts (app/seats.py). The seat map comes from District's booking
    # service and opens a checkout session per read, so reads are rare and capped.
    enable_seat_alerts: bool = True
    seat_release_min_seats: int = 8        # free seats jumping by this much (per class) = check the map
    seat_map_min_interval_seconds: int = 300   # per show
    seat_map_daily_cap_per_show: int = 20
    seat_map_hourly_cap: int = 60          # across the whole site
    seat_watches_per_user: int = 2  # seat alerts at once; WATCH_LIMIT_EXEMPT_EMAILS have no limit
    # Ticket watches running at once per account. Accounts listed in WATCH_LIMIT_EXEMPT_EMAILS
    # (comma-separated; kept out of the code because the repository is public) have no limit.
    watches_per_user: int = 2
    watch_limit_exempt_emails: str = ""

    def watch_limit_for(self, email: str | None) -> int | None:
        """How many watches this account may run at once; None = no limit."""
        exempt = {e.strip().lower() for e in self.watch_limit_exempt_emails.split(",") if e.strip()}
        return None if (email or "").strip().lower() in exempt else self.watches_per_user

    def seat_limit_for(self, email: str | None) -> int | None:
        """How many shows this account may follow for seat alerts at once; None = no limit."""
        return None if self.watch_limit_for(email) is None else self.seat_watches_per_user
    # BookMyShow's seat map is a plain read (no checkout session) and is the only place its
    # seat counts come from, so it is read on a timer: once a minute per followed show.
    bms_seat_map_min_interval_seconds: int = 60
    bms_seat_map_daily_cap_per_show: int = 1440
    bms_seat_map_hourly_cap: int = 600

    # Premium payments through Razorpay (test keys start rzp_test_). Without keys, paying is
    # switched off and premium can only be granted with scripts/set_premium.py.
    razorpay_key_id: str = ""
    razorpay_key_secret: str = ""
    razorpay_webhook_secret: str = ""   # optional: Dashboard -> Webhooks, for payment.captured
    premium_price_inr: int = 99
    premium_days: int = 30

    @field_validator("enable_seat_alerts", mode="before")
    @classmethod
    def _blank_seat_alerts(cls, v):
        return True if v is None or (isinstance(v, str) and not v.strip()) else v

    scheduler_enabled: bool = True
    enable_fake_source: bool = True  # a demo source for trying the app without hitting real sites

    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]

    # Keep-alive: ping our own public URL so a free Render instance never spins down
    # (it sleeps after ~15 min without inbound traffic, which would stop all polling).
    # Render sets RENDER_EXTERNAL_URL automatically; KEEPALIVE_URL overrides it.
    keepalive_url: str = ""
    render_external_url: str = ""
    keepalive_seconds: int = 300

    @property
    def keepalive_target(self) -> str:
        base = (self.keepalive_url or self.render_external_url).strip().rstrip("/")
        return f"{base}/api/health" if base and not base.endswith("/api/health") else base

    # Phone alarms: urgent push notifications through ntfy (the free ntfy app, Android and
    # iPhone). Each account subscribes to its own private topic on this server.
    ntfy_server: str = "https://ntfy.sh"

    # Accounts
    app_url: str = "http://localhost:5173"  # used for links in emails
    session_days: int = 30
    cookie_secure: bool = False  # set true when served over HTTPS


settings = Settings()
