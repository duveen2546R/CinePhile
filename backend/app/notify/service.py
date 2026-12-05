"""Send an email, record it in NotificationLog, and tell the owner's browser."""

from __future__ import annotations

from sqlmodel import Session

from .. import db
from ..models import NotificationLog
from .bus import bus
from .email import EmailMessage, EmailNotConfigured, get_sender


async def send_and_log(kind: str, msg: EmailMessage, event_ids: list[int] | None = None,
                       user_id: int | None = None) -> NotificationLog:
    status, error = "sent", None
    try:
        await get_sender().send(msg)
    except EmailNotConfigured as e:
        status, error = "skipped", str(e)
    except Exception as e:  # noqa: BLE001 - a failed email must never crash the poller
        status, error = "failed", f"{e.__class__.__name__}: {e}"[:500]

    log = NotificationLog(user_id=user_id, kind=kind, subject=msg.subject,
                          event_ids=event_ids or [], status=status, error=error)
    with Session(db.engine) as s:
        s.add(log)
        s.commit()
        s.refresh(log)
    if user_id is not None:
        bus.publish("notification", log.model_dump(mode="json"), user_id=user_id)
    return log
