"""Phone alarms (ntfy), a premium feature: set up, test, switch off, or get a new private topic."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session

from ..auth import current_user
from ..config import settings
from ..db import get_session
from ..models import PhoneAlarm, User
from ..notify.push import Push, alarm_for, new_topic, publish, subscribe_link

router = APIRouter(prefix="/phone-alarm", tags=["phone-alarm"])

NEEDS_DB = "Phone alarms need a database update first (run make db-schema)."


def premium_user(user: User = Depends(current_user)) -> User:
    from ..payments import is_premium
    if not is_premium(user):
        raise HTTPException(403, "Phone alarms are a premium feature.")
    return user


def _json(a: PhoneAlarm | None) -> dict:
    if a is None:
        return {"set_up": False, "enabled": False, "topic": None, "server": settings.ntfy_server, "link": None}
    return {"set_up": True, "enabled": a.enabled, "topic": a.topic, "server": settings.ntfy_server,
            "link": subscribe_link(a.topic)}


def _save(s: Session, a: PhoneAlarm) -> PhoneAlarm:
    try:
        s.add(a)
        s.commit()
        s.refresh(a)
        return a
    except Exception:  # noqa: BLE001 - the phone_alarms table isn't there yet
        s.rollback()
        raise HTTPException(503, NEEDS_DB)


@router.get("")
def get_alarm(s: Session = Depends(get_session), user: User = Depends(current_user)):
    from ..payments import is_premium
    return {**_json(alarm_for(s, user.id)), "premium": is_premium(user)}


@router.post("")
def set_up(s: Session = Depends(get_session), user: User = Depends(premium_user)):
    """Switch the phone alarm on (making a private topic the first time)."""
    a = alarm_for(s, user.id) or PhoneAlarm(user_id=user.id, topic=new_topic())
    a.enabled = True
    return _json(_save(s, a))


@router.post("/off")
def switch_off(s: Session = Depends(get_session), user: User = Depends(current_user)):
    a = alarm_for(s, user.id)
    if a is not None and a.enabled:
        a.enabled = False
        a = _save(s, a)
    return _json(a)


@router.post("/new-topic")
def new_private_topic(s: Session = Depends(get_session), user: User = Depends(premium_user)):
    """A fresh topic, e.g. if the old one was shared by mistake. Subscribe to the new one."""
    a = alarm_for(s, user.id) or PhoneAlarm(user_id=user.id, topic="")
    a.topic, a.enabled = new_topic(), True
    return _json(_save(s, a))


@router.post("/test")
async def test_alarm(s: Session = Depends(get_session), user: User = Depends(premium_user)):
    a = alarm_for(s, user.id)
    if a is None:
        raise HTTPException(409, "Set up the phone alarm first.")
    ok = await publish(a.topic, Push(title="Cinephile test alarm",
                                     message="This is how tickets opening will ring your phone.",
                                     url=settings.app_url, tags=("bell",), button="Open Cinephile"))
    if not ok:
        raise HTTPException(502, "ntfy didn't accept the test alarm. Try again in a minute.")
    return {"sent": True}
