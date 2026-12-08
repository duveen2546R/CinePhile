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
# Emails mirror the site: pure black, off-white tight grotesk, a serif italic "Cinephile."
# wordmark, a huge light headline with one serif italic accent, rounded dark cards with small
# ✳ chips, and pill buttons. Built the way email clients need it: tables, inline styles, no
# external CSS. Web fonts load in Apple Mail; Gmail and Outlook fall back to Helvetica/Arial
# and Georgia italic, which keep the same feel.

_e = html.escape

BG = "#000000"
FG = "#f2f2f0"
MUTED = "#8c8c8a"   # solid stand-in for 40 % off-white (email clients mishandle alpha)
SOFT = "#b4b4b1"
LINE = "#262626"
SURFACE = "#1e1e1e"
GREEN = "#7ee2a8"
AMBER = "#f1c27a"
SANS = "'Inter Tight', 'Helvetica Neue', Helvetica, Arial, sans-serif"
SERIF = "'Instrument Serif', Georgia, 'Times New Roman', serif"
FONTS_LINK = ('<link href="https://fonts.googleapis.com/css2?family=Inter+Tight:ital,wght@0,300;0,400;0,500;0,600;'
              '1,600&family=Instrument+Serif:ital@0;1&display=swap" rel="stylesheet">')


def _chip(label: str, light: bool = False) -> str:
    bg, fg = (FG, BG) if light else (SURFACE, FG)
    return (f'<span style="display:inline-block;background:{bg};color:{fg};border-radius:6px;padding:8px 14px 9px;'
            f'font-family:{SANS};font-size:12px;font-weight:600;line-height:1;">&#10035;&nbsp;{_e(label)}</span>')


def _button(label: str, url: str, light: bool = True) -> str:
    bg, fg = (FG, BG) if light else (SURFACE, FG)
    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>'
        f'<td bgcolor="{bg}" style="background:{bg};border-radius:999px;">'
        f'<a href="{_e(url)}" target="_blank" style="display:inline-block;padding:17px 30px;font-family:{SANS};'
        f'font-size:14px;font-weight:600;color:{fg};text-decoration:none;border-radius:999px;">{_e(label)}</a>'
        "</td></tr></table>"
    )


def _layout(*, preheader: str, kicker: str, headline: str, body: str, footer: str) -> str:
    """The shared frame: wordmark + pill, chip kicker, big headline, content, footer."""
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark"><meta name="supported-color-schemes" content="dark">
{FONTS_LINK}
<title>Cinephile</title></head>
<body style="margin:0;padding:0;background:{BG};">
<span style="display:none;max-height:0;overflow:hidden;opacity:0;color:{BG};">{_e(preheader)}</span>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{BG}" style="background:{BG};">
<tr><td align="center" style="padding:0 18px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:600px;">
<tr><td style="padding:34px 0 10px;">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>
    <td style="font-family:{SERIF};font-style:italic;font-size:38px;line-height:1;color:{FG};letter-spacing:-0.5px;">Cinephile.</td>
    <td align="right"><span style="display:inline-block;background:{SURFACE};color:{FG};border-radius:999px;padding:12px 22px;
      font-family:{SANS};font-size:13px;font-weight:600;">Ticket alerts</span></td>
  </tr></table>
</td></tr>
<tr><td style="padding:46px 0 0;">{_chip(kicker)}</td></tr>
<tr><td style="padding:18px 0 30px;font-family:{SANS};font-size:46px;line-height:1.0;font-weight:400;color:{FG};
  letter-spacing:-2px;">{headline}</td></tr>
<tr><td style="padding:0 0 10px;font-family:{SANS};color:{FG};">{body}</td></tr>
<tr><td style="padding:26px 0 44px;border-top:1px solid {LINE};font-family:{SANS};font-size:13px;line-height:1.6;
  color:{MUTED};">{footer}</td></tr>
</table></td></tr></table></body></html>"""


def _p(text_html: str, size: int = 17) -> str:
    return (f'<p style="margin:0 0 18px;font-size:{size}px;line-height:1.5;font-weight:400;'
            f'letter-spacing:-0.1px;color:{SOFT};">{text_html}</p>')


def _site(source: str | None) -> str:
    """The ticketing site's display name ("BookMyShow", not "Bookmyshow")."""
    from ..sources import label
    return label(source or "district")


def _accent(text: str) -> str:
    """A serif italic word inside a headline, like the site's statement."""
    return f'<em style="font-family:{SERIF};font-style:italic;font-weight:400;letter-spacing:-0.5px;">{_e(text)}</em>'


def _opened_block(e: ShowEvent, where: str, already: bool) -> str:
    """Bookings-open card: light chip when confirmed, dark chip when only probable."""
    likely = e.confidence == "likely"
    when = f"{e.show_datetime:%a %d %b}" if e.show_datetime else ""
    label = "Unconfirmed" if likely else ("Already open" if already else "Tickets opened")
    note = ("Your theatre opened this date, but District doesn't confirm which movie until closer to "
            "the day. Check before booking.") if likely else ""
    btn = ""
    if e.booking_url:
        btn = ('<div style="padding-top:22px;">' + _button(f"Book on {_site(e.source)}", e.booking_url) + "</div>")
    return (
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin:0 0 26px;">'
        f'<tr><td bgcolor="{SURFACE}" style="background:{SURFACE};border-radius:8px;padding:22px 22px 24px;font-family:{SANS};">'
        f'{_chip(label, light=not likely)}'
        f'<div style="font-size:34px;line-height:1.02;font-weight:500;color:{FG};letter-spacing:-1.4px;padding:22px 0 6px;">'
        f'{_e(e.movie_name)} <span style="color:{MUTED};font-weight:300;">&rarr;</span></div>'
        + (f'<div style="font-size:17px;color:{FG};letter-spacing:-0.2px;padding-bottom:2px;">{_e(e.venue_name)}</div>'
           if e.venue_name else "")
        + (f'<div style="font-size:18px;color:{MUTED};letter-spacing:-0.2px;">{_e(when)}{_e(where)}</div>'
           if when or where else "")
        + (f'<div style="font-size:14px;color:{SOFT};padding-top:12px;line-height:1.45;">{_e(note)}</div>' if note else "")
        + btn + "</td></tr></table>"
    )


def _show_row(s: ShowEvent) -> str:
    """One row: date and time, title, theatre and format, Book pill."""
    day = f"{s.show_datetime:%a %d %b}" if s.show_datetime else ""
    time = f"{s.show_datetime:%I:%M %p}".lstrip("0").lower().replace(" ", "") if s.show_datetime else ""
    details = ", ".join(x for x in (s.format, s.language) if x)
    book = (f'<a href="{_e(s.booking_url)}" target="_blank" style="display:inline-block;padding:11px 18px;'
            f'background:{FG};color:{BG};font-family:{SANS};font-size:13px;font-weight:600;text-decoration:none;'
            f'border-radius:999px;white-space:nowrap;">Book</a>') if s.booking_url else ""
    return (
        f'<tr><td style="border-top:1px solid {LINE};padding:18px 0;">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>'
        f'<td valign="top" style="font-family:{SANS};">'
        f'<div style="font-size:13px;font-weight:600;color:{MUTED};">{_e(day)} &nbsp;{_e(time)}</div>'
        f'<div style="font-size:24px;line-height:1.1;font-weight:500;color:{FG};letter-spacing:-0.8px;padding:6px 0 4px;">{_e(s.movie_name)}</div>'
        f'<div style="font-size:15px;color:{SOFT};">{_e(s.venue_name or "")}</div>'
        f'<div style="font-size:13px;color:{MUTED};padding-top:2px;">{_e(details)}</div>'
        "</td>"
        f'<td valign="middle" align="right" width="80" style="padding-left:12px;">{book}</td>'
        "</tr></table></td></tr>"
    )


def _footer(reason: str) -> str:
    app = settings.app_url.rstrip("/")
    return (f"All times are IST. {_e(reason)}<br>"
            f'<a href="{_e(app)}" target="_blank" style="color:{FG};font-weight:600;">Manage your watches &rarr;</a>')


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
            place = f" at {opened[0].venue_name}" if opened[0].venue_name else where
            subject = f"🎟️ {label}: {movie}{place}{on(opened[0])}"
        headline = f"{_e(movie)}{_e(on(opened[0]))} is {_accent('open.')}"
    elif len(shows) == 1 and len(movies) == 1:
        s = shows[0]
        subject = (f"🎟️ {s.movie_name} – {s.format} at {s.venue_name}, "
                   f"{s.show_datetime:%a %d %b %I:%M %p}")
        headline = f"A new {_accent('show')} for {_e(s.movie_name)}"
    else:
        n = len(shows)
        subject = f"🎟️ {n} new show{'s' if n != 1 else ''}: {', '.join(movies)}{where}"
        headline = f"{n} new {_accent('show' + ('s' if n != 1 else ''))} for {_e(', '.join(movies))}"

    # plain-text part
    text_lines: list[str] = []
    for e in opened:
        head = "MOVIE BOOKING UNCONFIRMED" if e.confidence == "likely" else "BOOKINGS OPEN"
        place = f" at {e.venue_name}" if e.venue_name else where
        text_lines.append(f"{head}: {e.movie_name}{place}{on(e)} {e.booking_url or ''}{maybe(e)}".strip())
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
            body += _p(f'<b style="color:{FG};font-weight:600;">Shows found so far</b>', 15)
        body += (f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
                 f'style="margin-bottom:4px;">'
                 + "".join(_show_row(s) for s in shows) + "</table>")
    kicker = f"Ticket alert{where}" if not opened else ("Tickets opened" + where)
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
        + f'<div style="background:{SURFACE};border-radius:8px;padding:14px 16px;font-family:Menlo,Consolas,monospace;'
          f'font-size:13px;line-height:1.45;color:{SOFT};margin:4px 0 18px;">{_e(error)}</div>'
    )
    html_body = _layout(preheader=f"{source} isn't answering; alerts from it are paused.",
                        kicker="Site warning", headline=f"{_e(source)} isn't {_accent('responding.')}", body=body,
                        footer=_footer("You're getting this because you have a watch on this site."))
    return EmailMessage(subject, html_body, text, to)


def render_test(to: str) -> EmailMessage:
    text = "Your Cinephile alerts are set up. Ticket alerts will arrive at this address."
    body = (_p("This is a test from Cinephile. Ticket alerts will arrive at this address the moment "
               "a show you're watching opens.")
            + _button("Open Cinephile", settings.app_url))
    html_body = _layout(preheader=text, kicker="Test email", headline=f"Your alerts are {_accent('set up.')}",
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
        kicker="Your account is ready", headline=f"Welcome, {_accent(first + '.')}", body=body,
        footer=("You're getting this because this address was used to sign up for Cinephile. "
                "If that wasn't you, you can ignore this email."),
    )
    return EmailMessage("Welcome to Cinephile 🎟️", html_body, text, [to])


def render_password_reset(name: str, to: str, link: str, minutes: int) -> EmailMessage:
    first = name.split()[0] if name.strip() else "there"
    text = (
        f"Hi {first},\n\n"
        "Someone asked to reset the password for your Cinephile account.\n\n"
        f"Choose a new password here (the link works once, for {minutes} minutes):\n{link}\n\n"
        "If you didn't ask for this, ignore this email. Your password stays the same."
    )
    body = (
        _p(f"Hi {_e(first)}, someone asked to reset the password for your Cinephile account.")
        + _p(f"The button works once and expires in {minutes} minutes.")
        + _button("Choose a new password", link)
        + _p(f'<span style="font-size:13px;color:{MUTED};">Button not working? Paste this into your browser:<br>'
             f'<a href="{_e(link)}" style="color:{SOFT};word-break:break-all;">{_e(link)}</a></span>', 13)
    )
    html_body = _layout(
        preheader="Choose a new password for your Cinephile account.",
        kicker="Password reset", headline=f"Choose a new {_accent('password.')}", body=body,
        footer=("If you didn't ask for this, ignore this email. Your password stays the same "
                "and nobody can change it without this link."),
    )
    return EmailMessage("Reset your Cinephile password", html_body, text, [to])


def render_seat_release(watch: dict, rows: list[dict], to: list[str]) -> EmailMessage:
    """Premium: held-back rows of one exact show were released."""
    names = [r["row"] for r in rows]
    which = ("Row " if len(names) == 1 else "Rows ") + ", ".join(names)
    freed = sum(int(r["free"]) for r in rows)
    when = datetime.fromisoformat(watch["show_datetime"])
    show_line = f"{when:%a %d %b}, {when:%I:%M %p}".replace(" 0", " ")
    screen = " ".join(x for x in (watch.get("screen"), f"({watch['screen_label']})" if watch.get("screen_label") else None,
                                  watch.get("format")) if x)
    subject = f"🎟️ {which} released: {watch['movie_name']} · {watch['venue_name']} · {show_line}"
    detail_rows = "".join(
        f'<tr><td style="border-top:1px solid {LINE};padding:10px 0;font-family:{SANS};font-size:16px;color:{FG};">'
        f'{_e(r["area_label"])} · Row {_e(r["row"])}</td>'
        f'<td align="right" style="border-top:1px solid {LINE};padding:10px 0;font-family:{SANS};font-size:15px;color:{SOFT};">'
        f'{int(r["free"])} of {int(r["total"])} seats free</td></tr>' for r in rows)
    body = (
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin:0 0 22px;">'
        f'<tr><td bgcolor="{SURFACE}" style="background:{SURFACE};border-radius:8px;padding:22px;font-family:{SANS};">'
        f'{_chip("Seats released", light=True)}'
        f'<div style="font-size:30px;line-height:1.05;font-weight:500;color:{FG};letter-spacing:-1.2px;padding:20px 0 6px;">'
        f'{_e(watch["movie_name"])}</div>'
        f'<div style="font-size:16px;color:{SOFT};line-height:1.5;">{_e(watch["venue_name"])}<br>{_e(screen)}<br>'
        f'{_e(show_line)}{" · " + _e(watch["language"]) if watch.get("language") else ""}</div>'
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin-top:14px;">{detail_rows}</table>'
        + ('<div style="padding-top:22px;">' + _button(f"Pick your seats on {_site(watch.get('source'))}", watch["booking_url"]) + "</div>"
           if watch.get("booking_url") else "")
        + "</td></tr></table>"
        + _p("Released seats go fast. They were held back by the theatre until now; other people get them too.", 15)
    )
    text = (f"{which} released for {watch['movie_name']} at {watch['venue_name']}, {screen}, {show_line}.\n"
            + "\n".join(f"  {r['area_label']} row {r['row']}: {r['free']} of {r['total']} seats free" for r in rows)
            + f"\n\nBook: {watch.get('booking_url') or ''}\n\nManage your alerts: {settings.app_url}")
    html_body = _layout(preheader=f"{freed} seats just opened up in {which.lower()}.", kicker="Premium · seat alert",
                        headline=f"{_e(which)} just {_accent('opened up.')}", body=body,
                        footer=_footer("You're getting this because you follow this show's seats on Cinephile."))
    return EmailMessage(subject, html_body, text, to)


def render_seat_count_release(watch: dict, classes: list[dict], to: list[str]) -> EmailMessage:
    """Premium: seats suddenly freed up in a show's seat class, but the seat map (which says
    which rows) couldn't be read. Sent from the seat counts so nobody misses the release."""
    gained = sum(int(c["gained"]) for c in classes)
    when = datetime.fromisoformat(watch["show_datetime"])
    show_line = f"{when:%a %d %b}, {when:%I:%M %p}".replace(" 0", " ")
    screen = " ".join(x for x in (watch.get("screen"), f"({watch['screen_label']})" if watch.get("screen_label") else None,
                                  watch.get("format")) if x)
    names = ", ".join(c["area_label"] for c in classes)
    subject = f"🎟️ {gained} more seats just opened ({names}): {watch['movie_name']} · {watch['venue_name']} · {show_line}"
    detail_rows = "".join(
        f'<tr><td style="border-top:1px solid {LINE};padding:10px 0;font-family:{SANS};font-size:16px;color:{FG};">'
        f'{_e(c["area_label"])} · +{int(c["gained"])} seats</td>'
        f'<td align="right" style="border-top:1px solid {LINE};padding:10px 0;font-family:{SANS};font-size:15px;color:{SOFT};">'
        f'{int(c["free"])} of {int(c["total"])} free now</td></tr>' for c in classes)
    body = (
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin:0 0 22px;">'
        f'<tr><td bgcolor="{SURFACE}" style="background:{SURFACE};border-radius:8px;padding:22px;font-family:{SANS};">'
        f'{_chip("Seats opened", light=True)}'
        f'<div style="font-size:30px;line-height:1.05;font-weight:500;color:{FG};letter-spacing:-1.2px;padding:20px 0 6px;">'
        f'{_e(watch["movie_name"])}</div>'
        f'<div style="font-size:16px;color:{SOFT};line-height:1.5;">{_e(watch["venue_name"])}<br>{_e(screen)}<br>'
        f'{_e(show_line)}{" · " + _e(watch["language"]) if watch.get("language") else ""}</div>'
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin-top:14px;">{detail_rows}</table>'
        + ('<div style="padding-top:22px;">' + _button(f"Pick your seats on {_site(watch.get('source'))}", watch["booking_url"]) + "</div>"
           if watch.get("booking_url") else "")
        + "</td></tr></table>"
        + _p("We couldn't see which rows yet, so we're telling you straight away. If the row letters become "
             "available, they'll appear on your seat alert in Cinephile.", 15)
    )
    text = (f"{gained} more seats just opened for {watch['movie_name']} at {watch['venue_name']}, {screen}, {show_line}.\n"
            + "\n".join(f"  {c['area_label']}: +{c['gained']} (now {c['free']} of {c['total']} free)" for c in classes)
            + f"\n\nBook: {watch.get('booking_url') or ''}\n\nManage your alerts: {settings.app_url}")
    html_body = _layout(preheader=f"{gained} seats just freed up in {names}.", kicker="Premium · seat alert",
                        headline=f"{gained} more seats just {_accent('opened up.')}", body=body,
                        footer=_footer("You're getting this because you follow this show's seats on Cinephile."))
    return EmailMessage(subject, html_body, text, to)
