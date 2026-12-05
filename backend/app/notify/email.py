"""Alert emails, sent through Brevo's transactional email HTTPS API."""

from __future__ import annotations

import asyncio
import html
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

import httpx

from ..config import settings
from ..models import ShowEvent
from ..timeutil import fmt_ist

BREVO_URL = "https://api.brevo.com/v3/smtp/email"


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


class BrevoEmailSender:
    name = "Brevo"

    def __init__(self, api_key: str, sender: str, sender_name: str,
                 client: httpx.AsyncClient | None = None, retries: int = 2):
        self.api_key = api_key
        self.sender = sender
        self.sender_name = sender_name
        self.client = client
        self.retries = retries

    def configured(self) -> bool:
        return bool(self.api_key and self.sender and not self.sender.lower().endswith("@resend.dev"))

    async def send(self, msg: EmailMessage) -> None:
        if self.sender.lower().endswith("@resend.dev"):
            raise EmailNotConfigured("Set ALERT_EMAIL_FROM to a sender verified in Brevo; the old Resend test sender cannot be used")
        if not self.configured():
            raise EmailNotConfigured("Set BREVO_API_KEY and a verified ALERT_EMAIL_FROM to send email")
        if not msg.to:
            raise ValueError("email has no recipients")
        # one email per recipient, so people never see each other's address
        for addr in msg.to:
            await self._send_one(addr, msg)

    async def _send_one(self, addr: str, msg: EmailMessage) -> None:
        payload = {"sender": {"email": self.sender, "name": self.sender_name},
                   "to": [{"email": addr}], "subject": msg.subject,
                   "htmlContent": msg.html, "textContent": msg.text}
        headers = {"api-key": self.api_key, "accept": "application/json", "content-type": "application/json"}
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            delay = 1.5 * (attempt + 1)
            try:
                if self.client is not None:
                    r = await self.client.post(BREVO_URL, json=payload, headers=headers)
                else:
                    async with httpx.AsyncClient(timeout=15) as c:
                        r = await c.post(BREVO_URL, json=payload, headers=headers)
                if 200 <= r.status_code < 300:
                    try:
                        receipt = r.json().get("messageId")
                    except (ValueError, AttributeError):
                        receipt = None
                    if not isinstance(receipt, str) or not receipt.strip():
                        # Sending may have succeeded: don't automatically repeat
                        # an ambiguous response and risk a duplicate email.
                        raise RuntimeError("Brevo returned no messageId; check Transactional > Logs to confirm acceptance")
                    return
                last = RuntimeError(_explain_brevo_error(r.status_code, r.text))
                if 400 <= r.status_code < 500 and r.status_code != 429:
                    break  # invalid key / sender / account: retrying won't help
                retry_after = r.headers.get("retry-after", "")
                if retry_after.isdigit():
                    delay = max(delay, min(float(retry_after), 30))
            except httpx.HTTPError as e:
                last = e
            if attempt < self.retries:
                await asyncio.sleep(delay)
        raise last or RuntimeError("Brevo send failed")


def _explain_brevo_error(status: int, body: str) -> str:
    """Explain the account/sender errors that commonly prevent delivery."""
    low = body.lower()
    if "ip" in low and any(word in low for word in ("unrecogn", "unauthor", "not author", "whitelist")):
        return ("Brevo blocked this server's IP address. In Brevo > Security > Authorized IPs, "
                f"authorize the backend server's outbound IP. Brevo HTTP {status}.")
    if any(word in low for word in ("not active", "not activated", "not yet activated", "not enabled", "not yet enabled", "suspended")):
        return ("Brevo transactional sending is not active. Open Transactional > Email in Brevo "
                f"and complete account activation, or contact Brevo support. Brevo HTTP {status}.")
    if "sender" in low or ("domain" in low and any(word in low for word in ("verif", "authentic"))):
        return ("Brevo rejected the sender. Add and verify it in Settings > Senders, Domains, IPs > "
                f"Senders, then set ALERT_EMAIL_FROM to the same address. Brevo HTTP {status}.")
    if status == 401 or "key not found" in low or "invalid api" in low:
        return ("Brevo rejected BREVO_API_KEY. Generate an API key under SMTP & API > API keys "
                f"and restart the backend. Use an API key, not an SMTP key. Brevo HTTP {status}.")
    if status in (402, 429) or "credit" in low or "quota" in low:
        return f"Brevo's sending quota or rate limit was reached. Check Transactional credits and usage. Brevo HTTP {status}."
    return f"Brevo HTTP {status}: {body[:300]}"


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
        _sender = BrevoEmailSender(settings.brevo_api_key.strip(), settings.alert_email_from.strip(),
                                    settings.alert_email_from_name)
    return _sender


def set_sender(sender: EmailSender | None) -> None:
    global _sender
    _sender = sender


def email_configured() -> bool:
    s = get_sender()
    return s.configured() if isinstance(s, BrevoEmailSender) else True


def email_provider_label() -> str:
    return getattr(get_sender(), "name", "email")


# --------------------------------------------------------------------------- templates
# Emails mirror the site: salmon pink, a black band, the heavy slab CINEPHILE wordmark,
# bold black type, black buttons and playbill-style show rows divided by black rules.
# Built the way email clients need it: tables, inline styles, no external CSS. Web fonts
# load in Apple Mail; Gmail and Outlook fall back to Impact / Arial Black, which keep the
# heavy, condensed feel.

_e = html.escape

PINK = "#eeaaa7"
INK = "#000000"
MUTED = "#6e4d4b"
GREEN = "#0f6a3c"
AMBER = "#8a5200"
SLAB = "'Alfa Slab One', Impact, Haettenschweiler, 'Arial Narrow Bold', 'Arial Black', sans-serif"
SANS = "'Inter Tight', 'Helvetica Neue', Helvetica, Arial, sans-serif"
FONTS_LINK = ('<link href="https://fonts.googleapis.com/css2?family=Alfa+Slab+One&family=Inter+Tight:wght@600;700;800;900'
              '&display=swap" rel="stylesheet">')


def _button(label: str, url: str) -> str:
    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>'
        f'<td bgcolor="{INK}" style="background:{INK};border-radius:5px;">'
        f'<a href="{_e(url)}" target="_blank" style="display:inline-block;padding:13px 24px;font-family:{SANS};'
        f'font-size:17px;font-weight:800;color:{PINK};text-decoration:none;letter-spacing:-0.2px;">{_e(label)}</a>'
        "</td></tr></table>"
    )


def _layout(*, preheader: str, kicker: str, headline: str, body: str, footer: str) -> str:
    """The shared frame: black band, wordmark, kicker + headline, content, footer."""
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light"><meta name="supported-color-schemes" content="light">
{FONTS_LINK}
<title>Cinephile</title></head>
<body style="margin:0;padding:0;background:{PINK};">
<span style="display:none;max-height:0;overflow:hidden;opacity:0;color:{PINK};">{_e(preheader)}</span>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{PINK}" style="background:{PINK};">
<tr><td style="background:{INK};height:12px;line-height:12px;font-size:0;">&nbsp;</td></tr>
<tr><td align="center" style="padding:0 16px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:600px;">
<tr><td style="padding:30px 0 18px;border-bottom:2px solid {INK};">
  <div style="font-family:{SLAB};font-size:54px;line-height:0.95;color:{INK};letter-spacing:-1px;">CINEPHILE</div>
</td></tr>
<tr><td style="padding:28px 0 6px;font-family:{SANS};">
  <div style="font-size:15px;font-weight:800;color:{MUTED};letter-spacing:-0.1px;">{_e(kicker)}</div>
  <div style="font-size:34px;line-height:1.08;font-weight:900;color:{INK};letter-spacing:-1.2px;padding-top:6px;">{headline}</div>
</td></tr>
<tr><td style="padding:10px 0 8px;font-family:{SANS};color:{INK};">{body}</td></tr>
<tr><td style="padding:26px 0 40px;border-top:2px solid {INK};font-family:{SANS};font-size:13px;line-height:1.5;
  font-weight:600;color:{MUTED};">{footer}</td></tr>
</table></td></tr></table></body></html>"""


def _p(text_html: str, size: int = 17) -> str:
    return (f'<p style="margin:0 0 16px;font-size:{size}px;line-height:1.45;font-weight:600;'
            f'letter-spacing:-0.2px;color:{INK};">{text_html}</p>')


def _opened_block(e: ShowEvent, where: str, already: bool) -> str:
    """Bookings-open card: solid black when confirmed, dashed outline when only probable."""
    likely = e.confidence == "likely"
    when = f"{e.show_datetime:%a %d %b}" if e.show_datetime else ""
    label = "Movie booking unconfirmed" if likely else "Bookings are " + ("already open" if already else "open")
    note = ("Your theatre opened this date, but District doesn't confirm which movie until closer to "
            "the day. Check before booking.") if likely else ""
    bg, fg, border = (PINK, INK, f"3px dashed {INK}") if likely else (INK, PINK, f"3px solid {INK}")
    title_color = INK if likely else "#ffffff"
    btn = ""
    if e.booking_url:
        btn = (f'<a href="{_e(e.booking_url)}" target="_blank" style="display:inline-block;margin-top:14px;'
               f'padding:11px 20px;background:{fg};color:{bg};font-family:{SANS};font-size:16px;font-weight:800;'
               f'text-decoration:none;border-radius:5px;">Book on {_e(e.source.title())}</a>')
    return (
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin:6px 0 22px;">'
        f'<tr><td bgcolor="{bg}" style="background:{bg};border:{border};padding:20px 22px;font-family:{SANS};">'
        f'<div style="font-size:14px;font-weight:800;color:{fg};">{_e(label)}{_e(where)}</div>'
        f'<div style="font-family:{SLAB};font-size:36px;line-height:1.02;color:{title_color};padding:6px 0 4px;">{_e(e.movie_name)}</div>'
        + (f'<div style="font-size:20px;font-weight:900;color:{fg};letter-spacing:-0.5px;">{_e(when)}</div>' if when else "")
        + (f'<div style="font-size:14px;font-weight:600;color:{fg};padding-top:8px;line-height:1.4;">{_e(note)}</div>' if note else "")
        + btn + "</td></tr></table>"
    )


def _show_row(s: ShowEvent) -> str:
    """One playbill row: date and time, title, theatre and format, Book button."""
    day = f"{s.show_datetime:%a %d %b}" if s.show_datetime else ""
    time = f"{s.show_datetime:%I:%M %p}".lstrip("0").lower().replace(" ", "") if s.show_datetime else ""
    details = ", ".join(x for x in (s.format, s.language) if x)
    book = (f'<a href="{_e(s.booking_url)}" target="_blank" style="display:inline-block;padding:9px 16px;'
            f'background:{INK};color:{PINK};font-family:{SANS};font-size:15px;font-weight:800;text-decoration:none;'
            f'border-radius:5px;white-space:nowrap;">Book</a>') if s.booking_url else ""
    return (
        f'<tr><td style="border-top:2px solid {INK};padding:16px 0;">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>'
        f'<td valign="top" style="font-family:{SANS};">'
        f'<div style="font-size:15px;font-weight:900;color:{INK};letter-spacing:-0.2px;">{_e(day)} &nbsp;{_e(time)}</div>'
        f'<div style="font-family:{SLAB};font-size:26px;line-height:1.05;color:{INK};padding:4px 0 2px;">{_e(s.movie_name)}</div>'
        f'<div style="font-size:15px;font-weight:700;color:{INK};">{_e(s.venue_name or "")}</div>'
        f'<div style="font-size:14px;font-weight:800;color:{MUTED};padding-top:2px;">{_e(details)}</div>'
        "</td>"
        f'<td valign="middle" align="right" width="80" style="padding-left:12px;">{book}</td>'
        "</tr></table></td></tr>"
    )


def _footer(reason: str) -> str:
    app = settings.app_url.rstrip("/")
    return (f"All times are IST. {_e(reason)}<br>"
            f'<a href="{_e(app)}" target="_blank" style="color:{INK};font-weight:800;">Manage your watches</a>')


def render_digest(events: list[ShowEvent], to: list[str], city_name: str | None = None,
                  already: bool = False) -> EmailMessage:
    def on(e: ShowEvent) -> str:
        return f" for {e.show_datetime:%a %d %b}" if e.show_datetime else ""

    def maybe(e: ShowEvent) -> str:
        return (" Your theatre opened this date; District doesn't confirm which movie until closer "
                "to the day, so check before relying on it.") if e.confidence == "likely" else ""

    opened = [e for e in events if e.kind == "booking_opened"]
    shows = sorted((e for e in events if e.kind == "new_show"),
                   key=lambda e: (e.movie_name, e.show_datetime or datetime.min, e.venue_name or ""))
    movie = events[0].movie_name
    movies = sorted({e.movie_name for e in events})
    where = f" in {city_name}" if city_name else ""

    if opened:
        likely = opened[0].confidence == "likely"
        if already:
            label = "Awaiting movie confirmation" if likely else "Already open"
        else:
            label = "Awaiting movie confirmation" if likely else "Bookings open"
        if len(shows) == 1:
            s = shows[0]
            subject = (f"🎟️ {label}: {s.movie_name} – {s.format} at {s.venue_name}, "
                       f"{s.show_datetime:%a %d %b %I:%M %p}")
        else:
            subject = f"🎟️ {label}: {movie}{where}{on(opened[0])}"
        headline = f"{_e(movie)}{_e(on(opened[0]))}"
    elif len(shows) == 1 and len(movies) == 1:
        s = shows[0]
        subject = (f"🎟️ {s.movie_name} – {s.format} at {s.venue_name}, "
                   f"{s.show_datetime:%a %d %b %I:%M %p}")
        headline = f"New show for {_e(s.movie_name)}"
    else:
        n = len(shows)
        subject = f"🎟️ {n} new show{'s' if n != 1 else ''}: {', '.join(movies)}{where}"
        headline = f"{n} new show{'s' if n != 1 else ''} for {_e(', '.join(movies))}"

    # plain-text part
    text_lines: list[str] = []
    for e in opened:
        head = "MOVIE BOOKING UNCONFIRMED" if e.confidence == "likely" else "BOOKINGS OPEN"
        text_lines.append(f"{head}: {e.movie_name}{where}{on(e)} {e.booking_url or ''}{maybe(e)}".strip())
    by_venue: dict[str, list[ShowEvent]] = defaultdict(list)
    for s in shows:
        by_venue[f"{s.movie_name} @ {s.venue_name}"].append(s)
    for title, items in by_venue.items():
        text_lines.append(f"\n{title}")
        for s in items:
            when = fmt_ist(s.show_datetime) if s.show_datetime else ""
            text_lines.append(f"  {when} | {s.format} | {s.language or ''} | {s.booking_url or ''}")
    text_lines.append(f"\nAll times IST. Manage your watches: {settings.app_url}")

    body = "".join(_opened_block(e, where, already) for e in opened)
    if shows:
        if opened:
            body += _p("<b>Shows found so far:</b>", 16)
        body += (f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
                 f'style="margin-bottom:4px;">'
                 + "".join(_show_row(s) for s in shows) + "</table>")
    kicker = f"Ticket alert{where}" if not opened else ("Bookings opened" + where)
    html_body = _layout(
        preheader=subject.removeprefix("🎟️ "),
        kicker=kicker,
        headline=headline,
        body=body,
        footer=_footer(f"You're getting this because you watch {', '.join(movies)} on Cinephile."),
    )
    return EmailMessage(subject=subject, html=html_body, text="\n".join(text_lines).strip(), to=to)


def render_degraded(source: str, error: str, backoff_minutes: int, to: list[str]) -> EmailMessage:
    subject = f"⚠️ Cinephile: {source} is not responding"
    text = (f"{source} keeps refusing or failing requests:\n{error}\n\n"
            f"Cinephile will keep retrying (next try in about {backoff_minutes} min). "
            "You won't get alerts from this site until it recovers.")
    body = (
        _p(f"{_e(source)} keeps refusing or failing Cinephile's checks, so alerts from it are paused. "
           f"We'll keep retrying, next in about {backoff_minutes} min, and alerts resume on their own once it answers.")
        + f'<div style="border:2px dashed {INK};padding:12px 14px;font-family:Menlo,Consolas,monospace;'
          f'font-size:13px;line-height:1.4;color:{INK};margin:4px 0 18px;">{_e(error)}</div>'
    )
    html_body = _layout(preheader=f"{source} isn't answering; alerts from it are paused.",
                        kicker="Site warning", headline=f"{_e(source)} isn't responding", body=body,
                        footer=_footer("You're getting this because you have a watch on this site."))
    return EmailMessage(subject, html_body, text, to)


def render_test(to: str) -> EmailMessage:
    text = "Your Cinephile alerts are set up. Ticket alerts will arrive at this address."
    body = (_p("This is a test from Cinephile. Ticket alerts will arrive at this address the moment "
               "a show you're watching opens.")
            + _button("Open Cinephile", settings.app_url))
    html_body = _layout(preheader=text, kicker="Test email", headline="Your alerts are set up.",
                        body=body, footer=_footer("You asked for this test email in Cinephile."))
    return EmailMessage(subject="✅ Cinephile test email", html=html_body, text=text, to=[to])


def render_welcome(name: str, to: str, app_url: str) -> EmailMessage:
    first = name.split()[0] if name.strip() else "there"
    text = (
        f"Hi {first},\n\n"
        "Your Cinephile account is ready.\n\n"
        "Add a watch for any movie in your city and we'll email you here the moment tickets "
        "open for the shows you care about: the theatre, format (IMAX, 4DX, Dolby…), "
        "language and date you pick.\n\n"
        f"Add your first watch: {app_url}\n\n"
        "You're getting this because this address was used to sign up for Cinephile. "
        "If that wasn't you, you can ignore this email."
    )
    body = (
        _p("Tickets go on sale without warning. Cinephile gives you one.")
        + _p("Add a watch for any movie in your city and we'll email you here the moment tickets open "
             "for the shows you care about: the theatre, format (IMAX, 4DX, Dolby…), language and date you pick.")
        + _button("Add your first watch", app_url)
    )
    html_body = _layout(
        preheader="Your account is ready. Add a watch and we'll email you the moment tickets open.",
        kicker="Your account is ready", headline=f"Welcome, {_e(first)}.", body=body,
        footer=("You're getting this because this address was used to sign up for Cinephile. "
                "If that wasn't you, you can ignore this email."),
    )
    return EmailMessage("Welcome to Cinephile 🎟️", html_body, text, [to])
