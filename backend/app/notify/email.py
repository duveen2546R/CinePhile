"""Alert emails, sent through Resend (https://resend.com/docs/api-reference/emails/send-email)."""

from __future__ import annotations

import asyncio
import html
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Protocol

import httpx

from ..config import settings
from ..models import ShowEvent
from ..timeutil import fmt_ist

RESEND_URL = "https://api.resend.com/emails"


class EmailNotConfigured(Exception):
    pass


@dataclass
class EmailMessage:
    subject: str
    html: str
    text: str
    to: list[str] = field(default_factory=list)


class EmailSender(Protocol):
    async def send(self, msg: EmailMessage) -> None: ...


class ResendEmailSender:
    name = "Resend"

    def __init__(self, api_key: str, sender: str, sender_name: str,
                 client: httpx.AsyncClient | None = None, retries: int = 2):
        self.api_key = api_key
        self.sender = sender
        self.sender_name = sender_name
        self.client = client
        self.retries = retries

    def configured(self) -> bool:
        return bool(self.api_key and self.sender)

    def _from(self) -> str:
        name = self.sender_name.replace('"', "").strip()
        return f"{name} <{self.sender}>" if name else self.sender

    async def send(self, msg: EmailMessage) -> None:
        if not self.configured():
            raise EmailNotConfigured("Set RESEND_API_KEY and ALERT_EMAIL_FROM to send email")
        if not msg.to:
            raise ValueError("email has no recipients")
        # one email per recipient, so people never see each other's address
        for addr in msg.to:
            await self._send_one(addr, msg)

    async def _send_one(self, addr: str, msg: EmailMessage) -> None:
        payload = {"from": self._from(), "to": [addr], "subject": msg.subject,
                   "html": msg.html, "text": msg.text}
        headers = {"Authorization": f"Bearer {self.api_key}", "content-type": "application/json"}
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                if self.client is not None:
                    r = await self.client.post(RESEND_URL, json=payload, headers=headers)
                else:
                    async with httpx.AsyncClient(timeout=15) as c:
                        r = await c.post(RESEND_URL, json=payload, headers=headers)
                if r.status_code < 300:
                    return
                last = RuntimeError(_explain_resend_error(r.status_code, r.text))
                if 400 <= r.status_code < 500 and r.status_code != 429:
                    break  # bad key / unverified domain: retrying will not help
            except httpx.HTTPError as e:
                last = e
            await asyncio.sleep(1.5 * (attempt + 1))
        raise last or RuntimeError("Resend send failed")


def _explain_resend_error(status: int, body: str) -> str:
    """Turn Resend's common refusals into something you can act on."""
    low = body.lower()
    if "only send testing emails to your own email" in low:
        return ("Resend only lets this account email its own address until you verify a domain. "
                "In Resend go to Domains, add your domain, add the DNS records it shows, then set "
                f"ALERT_EMAIL_FROM to an address on that domain. Resend HTTP {status}.")
    if "domain is not verified" in low or ("domain" in low and "verify" in low):
        return ("Resend doesn't accept ALERT_EMAIL_FROM: its domain isn't verified. Verify the domain in "
                "Resend -> Domains, or use onboarding@resend.dev while testing (it can only email your "
                f"own Resend account address). Resend HTTP {status}.")
    if status == 401 or "api key is invalid" in low or "missing api key" in low:
        return f"Resend rejected the API key; check RESEND_API_KEY (it starts with 're_'). Resend HTTP {status}."
    if status == 403 and "restricted" in low:
        return ("This Resend API key isn't allowed to send. Create a key with 'Sending access' in "
                f"Resend -> API Keys. Resend HTTP {status}.")
    if status == 429:
        return f"Resend's rate or daily limit was reached (free plan: 100 a day). Resend HTTP {status}."
    return f"Resend HTTP {status}: {body[:300]}"


@dataclass
class RecordingSender:
    """Keeps messages in memory instead of sending them (tests)."""

    sent: list[EmailMessage] = field(default_factory=list)

    async def send(self, msg: EmailMessage) -> None:
        self.sent.append(msg)


_sender: EmailSender | None = None


def get_sender() -> EmailSender:
    global _sender
    if _sender is None:
        _sender = ResendEmailSender(settings.resend_api_key.strip(), settings.alert_email_from.strip(),
                                    settings.alert_email_from_name)
    return _sender


def set_sender(sender: EmailSender | None) -> None:
    global _sender
    _sender = sender


def email_configured() -> bool:
    s = get_sender()
    return s.configured() if isinstance(s, ResendEmailSender) else True


def email_provider_label() -> str:
    return getattr(get_sender(), "name", "email")


# --------------------------------------------------------------------------- templates

_e = html.escape


def render_digest(events: list[ShowEvent], to: list[str], city_name: str | None = None,
                  already: bool = False) -> EmailMessage:
    def on(e: ShowEvent) -> str:
        return f" for {e.show_datetime:%a %d %b}" if e.show_datetime else ""

    def maybe(e: ShowEvent) -> str:
        return (" Your theatre opened this date; District doesn't confirm which movie until closer "
                "to the day, so check before relying on it.") if e.confidence == "likely" else ""

    opened = [e for e in events if e.kind == "booking_opened"]
    shows = sorted((e for e in events if e.kind == "new_show"),
                   key=lambda e: (e.movie_name, e.venue_name or "", e.show_datetime))
    movie = events[0].movie_name
    movies = sorted({e.movie_name for e in events})
    where = f" in {city_name}" if city_name else ""

    if opened and not shows:
        likely = opened[0].confidence == "likely"
        if already:
            label = "Probably already open" if likely else "Already open"
        else:
            label = "Probably open" if likely else "Bookings open"
        subject = f"🎟️ {label}: {movie}{where}{on(opened[0])}"
    elif len(shows) == 1 and len(movies) == 1:
        s = shows[0]
        subject = (f"🎟️ {s.movie_name} – {s.format} at {s.venue_name}, "
                   f"{s.show_datetime:%a %d %b %I:%M %p}")
    else:
        subject = f"🎟️ {len(shows)} new show{'s' if len(shows) != 1 else ''}: {', '.join(movies)}{where}"

    text_lines: list[str] = []
    rows: list[str] = []
    for e in opened:
        head = "PROBABLY OPEN" if e.confidence == "likely" else "BOOKINGS OPEN"
        text_lines.append(f"{head}: {e.movie_name}{where}{on(e)} {e.booking_url or ''}{maybe(e)}".strip())
    by_venue: dict[str, list[ShowEvent]] = defaultdict(list)
    for s in shows:
        by_venue[f"{s.movie_name} @ {s.venue_name}"].append(s)
    for title, items in by_venue.items():
        text_lines.append(f"\n{title}")
        rows.append(
            f'<tr><td colspan="4" style="padding:14px 0 4px;font-weight:600;font-size:15px">'
            f"{_e(title)}</td></tr>"
        )
        for s in items:
            when = fmt_ist(s.show_datetime) if s.show_datetime else ""
            text_lines.append(f"  {when} | {s.format} | {s.language or ''} | {s.booking_url or ''}")
            link = (f'<a href="{_e(s.booking_url)}" style="color:#c2185b">Book now</a>'
                    if s.booking_url else "")
            rows.append(
                "<tr>"
                f'<td style="padding:4px 12px 4px 0">{_e(when)}</td>'
                f'<td style="padding:4px 12px 4px 0"><b>{_e(s.format or "")}</b></td>'
                f'<td style="padding:4px 12px 4px 0">{_e(s.language or "")}</td>'
                f'<td style="padding:4px 0">{link}</td>'
                "</tr>"
            )

    opened_html = "".join(
        f'<p style="font-size:16px;margin:0 0 12px"><b>{("Bookings are probably " if e.confidence == "likely" else "Bookings are ") + ("already open" if already else "open")}</b> for '
        f"<b>{_e(e.movie_name)}</b>{_e(where)}{_e(on(e))}."
        + (f' <a href="{_e(e.booking_url)}" style="color:#c2185b">Open on {_e(e.source)}</a>'
           if e.booking_url else "")
        + _e(maybe(e)) + "</p>"
        for e in opened
    )
    table = (f'<table style="border-collapse:collapse;font-size:14px">{"".join(rows)}</table>'
             if rows else "")
    body = (
        '<div style="font-family:-apple-system,Segoe UI,Roboto,sans-serif;color:#222;max-width:640px">'
        '<h2 style="margin:0 0 12px">Cinephile alert</h2>'
        f"{opened_html}{table}"
        '<p style="color:#888;font-size:12px;margin-top:20px">All times IST. '
        "Sent by your local Cinephile tracker.</p></div>"
    )
    return EmailMessage(subject=subject, html=body, text="\n".join(text_lines).strip(), to=to)


def render_degraded(source: str, error: str, backoff_minutes: int, to: list[str]) -> EmailMessage:
    subject = f"⚠️ Cinephile: {source} is not responding"
    text = (f"{source} keeps refusing or failing requests:\n{error}\n\n"
            f"Polling will retry with backoff (next try in about {backoff_minutes} min). "
            "You will not get alerts from this source until it recovers.")
    body = ('<div style="font-family:-apple-system,Segoe UI,Roboto,sans-serif">'
            f"<h3>{_e(source)} is not responding</h3><p><code>{_e(error)}</code></p>"
            f"<p>Polling will retry with backoff (next try in about {backoff_minutes} min). "
            "You will not get alerts from this source until it recovers.</p></div>")
    return EmailMessage(subject, body, text, to)


def render_test(to: str) -> EmailMessage:
    return EmailMessage(
        subject="✅ Cinephile test email",
        html="<p>Your Cinephile alerts are set up. Ticket alerts will arrive at this address.</p>",
        text="Your Cinephile alerts are set up. Ticket alerts will arrive at this address.",
        to=[to],
    )


def render_welcome(name: str, to: str, app_url: str) -> EmailMessage:
    first = name.split()[0] if name.strip() else "there"
    text = (
        f"Hi {first},\n\n"
        "Your Cinephile account is ready.\n\n"
        "Add a watch for any movie in your city and we'll email you here the moment tickets "
        "open for the shows you care about: the theatres, formats (IMAX, 4DX, Dolby…), "
        "language and dates you pick.\n\n"
        f"Add your first watch: {app_url}\n\n"
        "You're getting this because this address was used to sign up for Cinephile. "
        "If that wasn't you, you can ignore this email."
    )
    body = (
        '<div style="font-family:-apple-system,Segoe UI,Roboto,sans-serif;color:#000;max-width:560px">'
        '<div style="background:#eeaaa7;padding:28px 24px">'
        '<h1 style="margin:0;font-size:40px;letter-spacing:-0.02em">Welcome to Cinephile</h1></div>'
        '<div style="padding:24px">'
        f"<p style=\"font-size:17px\">Hi {_e(first)}, your account is ready.</p>"
        '<p style="font-size:16px;line-height:1.5">Add a watch for any movie in your city and '
        "we'll email you here the moment tickets open for the shows you care about: the "
        "theatres, formats (IMAX, 4DX, Dolby…), language and dates you pick.</p>"
        f'<p><a href="{_e(app_url)}" style="display:inline-block;background:#000;color:#eeaaa7;'
        'padding:12px 22px;font-weight:700;text-decoration:none;border-radius:4px">'
        "Add your first watch</a></p>"
        '<p style="color:#666;font-size:12px;margin-top:28px">You\'re getting this because this '
        "address was used to sign up for Cinephile. If that wasn't you, you can ignore this email.</p>"
        "</div></div>"
    )
    return EmailMessage("Welcome to Cinephile 🎟️", body, text, [to])
