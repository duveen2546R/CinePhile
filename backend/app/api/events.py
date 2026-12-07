import asyncio
import json
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlmodel import Session, col, select

from .. import db
from ..auth import current_user, user_from_request
from ..db import get_session
from ..models import NotificationLog, ShowEvent, User
from ..notify.bus import bus

router = APIRouter(tags=["events"])

HEARTBEAT_SECONDS = 15


@router.get("/events")
def list_events(
    limit: int = Query(100, ge=1, le=1000),
    watch_id: Optional[int] = None,
    s: Session = Depends(get_session),
    user: User = Depends(current_user),
):
    q = (select(ShowEvent).where(ShowEvent.user_id == user.id)
         .order_by(col(ShowEvent.id).desc()).limit(limit))
    if watch_id is not None:
        q = q.where(ShowEvent.watch_id == watch_id)
    return [e.model_dump(mode="json") for e in s.exec(q).all()]


@router.get("/feed")
def feed(s: Session = Depends(get_session), user: User = Depends(current_user)):
    """The Openings tab: your openings with their show times, plus (premium) other movies that
    just opened at the theatres and dates you watch."""
    from ..openings import my_openings, nearby_openings, seat_releases
    from ..payments import is_premium
    premium = is_premium(user)
    return {"premium": premium, "mine": my_openings(s, user),
            "nearby": nearby_openings(s, user) if premium else None,
            "seats": seat_releases(s, user) if premium else None}


def _sse(event: str, data) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


@router.get("/events/stream")
async def stream(request: Request):
    """Server-Sent Events for the signed-in user: show_event, watch, source_health, notification.

    The sign-in check uses its own short session: a Depends() session would stay open
    (idle in a transaction, holding a pooled connection) for as long as the tab is open.
    """
    with Session(db.engine) as s:
        user = user_from_request(s, request)
        user_id = user.id if user else None
    if user_id is None:
        raise HTTPException(401, "Sign in to continue.")
    queue = bus.subscribe(user_id)

    async def gen():
        try:
            yield "retry: 3000\n\n"
            yield _sse("hello", {"subscribers": bus.subscriber_count})
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_SECONDS)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                yield _sse(msg["type"], msg["data"])
        finally:
            bus.unsubscribe(queue)

    return StreamingResponse(
        gen(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/notifications")
def list_notifications(limit: int = Query(50, ge=1, le=500), s: Session = Depends(get_session),
                       user: User = Depends(current_user)):
    q = (select(NotificationLog).where(NotificationLog.user_id == user.id)
         .order_by(col(NotificationLog.id).desc()).limit(limit))
    return [n.model_dump(mode="json") for n in s.exec(q).all()]
