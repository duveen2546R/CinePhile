"""Buy premium with Razorpay: create an order, verify the payment, and Razorpay's webhook."""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from ..auth import current_user
from ..config import settings
from ..db import get_session
from ..models import PremiumPayment, User
from ..payments import (
    PaymentError,
    checkout_signature_ok,
    configured,
    get_razorpay,
    is_premium,
    mark_paid,
    webhook_signature_ok,
)
from ..timeutil import now_ist

log = logging.getLogger("cinephile.payments")

UNAVAILABLE = "Payments are temporarily unavailable. Please try again in a little while; you haven't been charged."


def _payment_failed(e: PaymentError) -> HTTPException:
    """Razorpay's own error goes to the server log; visitors get a plain message. 401/403 means
    the server's Razorpay keys are wrong (check RAZORPAY_KEY_ID / RAZORPAY_KEY_SECRET)."""
    if e.status in (401, 403):
        log.error("Razorpay rejected our API keys (HTTP %s). Check RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET.", e.status)
    else:
        log.error("Razorpay call failed: %s", e)
    return HTTPException(503, UNAVAILABLE)
router = APIRouter(prefix="/premium", tags=["premium"])


def status(user: User) -> dict:
    return {
        "premium": is_premium(user),
        "premium_until": user.premium_until.isoformat() if user.premium_until else None,
        "granted": bool(user.premium),            # switched on by hand, no expiry
        "can_pay": configured(),
        "price_inr": settings.premium_price_inr,
        "days": settings.premium_days,
    }


@router.get("")
def get_status(user: User = Depends(current_user)):
    return status(user)


@router.post("/order")
async def create_order(s: Session = Depends(get_session), user: User = Depends(current_user)):
    if not configured():
        raise HTTPException(503, "Payments aren't set up yet.")
    amount = settings.premium_price_inr * 100
    try:
        order = await get_razorpay().create_order(
            amount, receipt=f"u{user.id}-{int(now_ist().timestamp())}",
            notes={"user_id": str(user.id), "product": "cinephile_premium", "days": str(settings.premium_days)})
    except PaymentError as e:
        raise _payment_failed(e)
    if (order.get("amount") != amount or order.get("currency") != "INR"
            or not str(order.get("id", "")).startswith("order_")):
        raise HTTPException(502, "Razorpay returned an unexpected order.")
    s.add(PremiumPayment(user_id=user.id, order_id=order["id"], amount=amount, days=settings.premium_days))
    s.commit()
    return {"order_id": order["id"], "amount": amount, "currency": "INR",
            "key_id": settings.razorpay_key_id.strip(), "name": user.name, "email": user.email,
            "description": f"Cinephile Premium · {settings.premium_days} days of seat-release alerts"}


class VerifyBody(BaseModel):
    razorpay_order_id: str = Field(min_length=1, max_length=64)
    razorpay_payment_id: str = Field(min_length=1, max_length=64)
    razorpay_signature: str = Field(min_length=1, max_length=256)


@router.post("/verify")
async def verify(body: VerifyBody, s: Session = Depends(get_session), user: User = Depends(current_user)):
    if not configured():
        # Without the secret the signature check would be meaningless.
        raise HTTPException(503, "Payments aren't set up yet.")
    order = s.exec(select(PremiumPayment).where(PremiumPayment.order_id == body.razorpay_order_id)).first()
    if order is None or order.user_id != user.id:
        raise HTTPException(404, "We couldn't find that payment.")
    if order.status == "paid":
        return status(s.get(User, user.id))
    if not checkout_signature_ok(body.razorpay_order_id, body.razorpay_payment_id, body.razorpay_signature):
        raise HTTPException(400, "The payment couldn't be verified. You haven't been charged twice; contact us if "
                                 "money left your account.")
    # Ask Razorpay directly as well: right order, right amount, money actually taken.
    try:
        pay = await get_razorpay().payment(body.razorpay_payment_id)
        if pay.get("order_id") != order.order_id or pay.get("amount") != order.amount \
                or pay.get("currency") != order.currency:
            raise HTTPException(400, "That payment doesn't match this order.")
        if pay.get("status") == "authorized":
            # Authorised isn't paid: take the money now, or Razorpay would refund it later.
            pay = await get_razorpay().capture(body.razorpay_payment_id, order.amount, order.currency)
    except PaymentError as e:
        log.error("Couldn't confirm payment %s for order %s: %s", body.razorpay_payment_id, order.order_id, e)
        raise HTTPException(503, "We couldn't confirm your payment with Razorpay just now. If you were charged, "
                                 "premium switches on automatically; otherwise please try again shortly.")
    if pay.get("status") != "captured":
        raise HTTPException(400, "The payment isn't complete yet. If you were charged, premium switches on "
                                 "automatically within a few minutes.")
    return status(mark_paid(s, order, body.razorpay_payment_id))


@router.post("/webhook")
async def webhook(request: Request, s: Session = Depends(get_session)):
    """Razorpay → us, for payments whose browser closed before /verify. Signed with the
    webhook secret; anything unsigned or unknown is ignored."""
    raw = await request.body()
    if not webhook_signature_ok(raw, request.headers.get("x-razorpay-signature", "")):
        raise HTTPException(400, "bad signature")
    try:
        event = json.loads(raw)
    except ValueError:
        raise HTTPException(400, "bad body")
    if event.get("event") not in ("payment.captured", "order.paid"):
        return {"ok": True, "ignored": event.get("event")}
    pay = (((event.get("payload") or {}).get("payment") or {}).get("entity")) or {}
    order = s.exec(select(PremiumPayment).where(PremiumPayment.order_id == pay.get("order_id"))).first()
    if order is None:
        return {"ok": True, "ignored": "unknown order"}
    if pay.get("amount") != order.amount or pay.get("currency") != order.currency:
        log.warning("webhook amount/currency mismatch for %s", order.order_id)
        return {"ok": True, "ignored": "amount mismatch"}
    if pay.get("status") != "captured":
        return {"ok": True, "ignored": f"payment {pay.get('status')}"}
    mark_paid(s, order, pay.get("id") or "")
    return {"ok": True}
