"""Premium payments through Razorpay (Standard Checkout).

Flow:
1. The browser asks for an order: we create it on Razorpay for PREMIUM_PRICE_INR and save it.
2. Razorpay's checkout takes the payment and hands the browser (order id, payment id,
   signature). The browser sends those to /premium/verify.
3. We check the signature with our secret (HMAC-SHA256 of "order_id|payment_id"), confirm the
   payment with Razorpay's API (right order, right amount, captured or authorised), and only
   then extend the account's premium by PREMIUM_DAYS.
4. If the browser closes before step 3, Razorpay's webhook (payment.captured / order.paid),
   signed with the webhook secret, completes the same order.

Marking an order paid is idempotent, so the browser and the webhook can both arrive.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timedelta
from typing import Optional

import httpx
from sqlalchemy import update
from sqlmodel import Session

from .config import settings
from .models import PremiumPayment, User
from .timeutil import now_ist

API = "https://api.razorpay.com/v1"


class PaymentError(Exception):
    """A Razorpay call failed. `status` is Razorpay's HTTP status (None: couldn't reach it)."""

    def __init__(self, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.status = status


def configured() -> bool:
    return bool(settings.razorpay_key_id.strip() and settings.razorpay_key_secret.strip())


def is_premium(user: Optional[User], now: Optional[datetime] = None) -> bool:
    if user is None:
        return False
    return bool(user.premium) or bool(user.premium_until and user.premium_until > (now or now_ist()))


def _sign(secret: str, message: bytes) -> str:
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def checkout_signature_ok(order_id: str, payment_id: str, signature: str) -> bool:
    expected = _sign(settings.razorpay_key_secret.strip(), f"{order_id}|{payment_id}".encode())
    return hmac.compare_digest(expected, (signature or "").strip())


def webhook_signature_ok(body: bytes, signature: str) -> bool:
    secret = settings.razorpay_webhook_secret.strip()
    return bool(secret) and hmac.compare_digest(_sign(secret, body), (signature or "").strip())


class Razorpay:
    """The two Razorpay API calls we need. `client` is replaceable in tests."""

    def __init__(self, client: Optional[httpx.AsyncClient] = None):
        self.client = client

    async def _call(self, method: str, path: str, **kw) -> dict:
        auth = (settings.razorpay_key_id.strip(), settings.razorpay_key_secret.strip())
        try:
            if self.client is not None:
                r = await self.client.request(method, f"{API}{path}", auth=auth, **kw)
            else:
                async with httpx.AsyncClient(timeout=20) as c:
                    r = await c.request(method, f"{API}{path}", auth=auth, **kw)
        except httpx.HTTPError as e:
            raise PaymentError(f"Couldn't reach Razorpay: {e.__class__.__name__}") from e
        if r.status_code >= 400:
            try:
                why = r.json().get("error", {}).get("description") or r.text[:200]
            except ValueError:
                why = r.text[:200]
            raise PaymentError(f"Razorpay said no ({r.status_code}): {why}", status=r.status_code)
        return r.json()

    async def create_order(self, amount: int, receipt: str, notes: dict) -> dict:
        return await self._call("POST", "/orders", json={"amount": amount, "currency": "INR",
                                                         "receipt": receipt, "notes": notes})

    async def payment(self, payment_id: str) -> dict:
        return await self._call("GET", f"/payments/{payment_id}")

    async def capture(self, payment_id: str, amount: int, currency: str = "INR") -> dict:
        """Take the money for an authorised payment (otherwise Razorpay refunds it later)."""
        return await self._call("POST", f"/payments/{payment_id}/capture",
                                json={"amount": amount, "currency": currency})


_razorpay = Razorpay()


def get_razorpay() -> Razorpay:
    return _razorpay


def set_razorpay(r: Razorpay) -> None:
    global _razorpay
    _razorpay = r


def mark_paid(s: Session, order: PremiumPayment, payment_id: str) -> User:
    """Record the payment and extend premium, exactly once per order.

    The browser (/verify) and Razorpay's webhook can arrive at the same moment. The order is
    claimed with a conditional update (status 'created' -> 'paid'); only the caller whose
    update changed the row extends premium."""
    now = now_ist()
    claimed = s.execute(
        update(PremiumPayment)
        .where(PremiumPayment.id == order.id, PremiumPayment.status == "created")
        .values(status="paid", payment_id=payment_id, paid_at=now)
    ).rowcount
    if claimed == 1:
        user = s.get(User, order.user_id)
        start = user.premium_until if user.premium_until and user.premium_until > now else now
        user.premium_until = start + timedelta(days=order.days)
        s.add(user)
    s.commit()
    user = s.get(User, order.user_id)
    s.refresh(user)
    return user
