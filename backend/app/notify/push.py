"""Phone alarms through ntfy (https://ntfy.sh).

Email is easy to miss when tickets open at midnight. With the free ntfy app (Android and
iPhone) subscribed to the account's private topic, the phone rings with an urgent alert.

* Each account gets a long random topic name; knowing it is the only way to read the alerts.
* Alerts go out at ntfy's highest priority ("urgent"), tapping one opens the booking page.
* A missing phone_alarms table (migration not run yet) or ntfy being down never stops the email.
* Premium only: alarms go out only while the account is premium, for every ticket alert (even
  tickets already open when the watch was added) and every seat release.
"""

from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass
from typing import Optional

import httpx
from sqlmodel import Session

from .. import db
from ..config import settings

log = logging.getLogger("cinephile.push")


@dataclass
class Push:
    """One phone alarm waiting to go out."""

    title: str
    message: str
    url: Optional[str] = None
    tags: tuple[str, ...] = ("rotating_light",)
    button: str = "Book now"  # label of the button that opens `url`


TOPIC_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"


def new_topic() -> str:
    """'cinephile-' + 24 random letters and digits (about 124 bits): unguessable, and easy to
    type into the ntfy app if the link can't be opened."""
    return "cinephile-" + "".join(secrets.choice(TOPIC_ALPHABET) for _ in range(24))


def alarm_for(s: Session, user_id: int):
    """The account's PhoneAlarm row, or None (none set up, or the table isn't there yet)."""
    from ..models import PhoneAlarm
    try:
        return s.get(PhoneAlarm, user_id)
    except Exception:  # noqa: BLE001 - table missing: run `make db-schema`
        s.rollback()
        return None


def subscribe_link(topic: str) -> str:
    """Opens the topic in the ntfy app on the phone (falls back to the web page)."""
    server = settings.ntfy_server.rstrip("/")
    return f"{server}/{topic}"


async def publish(topic: str, push: Push) -> bool:
    """Send one urgent alert to a topic. Returns whether ntfy accepted it."""
    body = {"topic": topic, "title": push.title[:250], "message": push.message[:4000], "priority": 5,
            "tags": list(push.tags)}
    if push.url:
        body["click"] = push.url
        body["actions"] = [{"action": "view", "label": push.button, "url": push.url, "clear": True}]
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post(settings.ntfy_server.rstrip("/") + "/", json=body)
        if r.status_code >= 400:
            log.warning("ntfy refused an alert (HTTP %s): %s", r.status_code, r.text[:200])
            return False
        return True
    except httpx.HTTPError as e:
        log.warning("ntfy alert failed: %s", e)
        return False


async def send_push(user_id: Optional[int], push: Push) -> bool:
    """Ring this account's phone, if it has a phone alarm switched on and is premium."""
    from ..models import User
    from ..payments import is_premium
    if user_id is None:
        return False
    with Session(db.engine) as s:
        if not is_premium(s.get(User, user_id)):
            return False  # premium ended: the email still goes out
        alarm = alarm_for(s, user_id)
        topic = alarm.topic if alarm is not None and alarm.enabled else None
    return await publish(topic, push) if topic else False
