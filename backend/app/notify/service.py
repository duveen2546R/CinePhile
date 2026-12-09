"""Send an email, record it in NotificationLog, and tell the owner's browser."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from sqlmodel import Session

from .. import db
from ..models import NotificationLog
from .bus import bus
from .email import EmailMessage, EmailNotConfigured, get_sender
from .push import Push, send_push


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


@dataclass
class Mail:
    """One email waiting to go out (see send_many)."""

    kind: str
    msg: EmailMessage
    event_ids: list[int] = field(default_factory=list)
    user_id: int | None = None
    push: Push | None = None  # also ring the owner's phone (if they set up a phone alarm)


async def send_many(mails: list[Mail], limit: int | None = None) -> list[NotificationLog]:
    """Send several emails at the same time, at most `limit` at once (EMAIL_PARALLEL, 10).

    When tickets open for a popular show, everyone following it hears within seconds instead
    of one after another. Each email is still logged and pushed to its owner's browser, and
    one failing email never stops the others (send_and_log records the failure)."""
    from ..config import settings

    if not mails:
        return []
    gate = asyncio.Semaphore(max(1, limit or settings.email_parallel))

    async def one(m: Mail) -> NotificationLog:
        async with gate:
            if m.push is not None:  # the phone alarm and the email at the same moment
                ring = asyncio.ensure_future(send_push(m.user_id, m.push))
            sent = await send_and_log(m.kind, m.msg, m.event_ids, user_id=m.user_id)
            if m.push is not None:
                try:
                    await ring
                except Exception:  # noqa: BLE001 - a failed alarm never affects the email
                    pass
            return sent

    return list(await asyncio.gather(*(one(m) for m in mails)))
