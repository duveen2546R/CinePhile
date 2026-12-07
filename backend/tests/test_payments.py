"""Premium through Razorpay: only a verified, captured payment unlocks seat alerts."""

import asyncio
import hashlib
import hmac
import json
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import db
from app.config import settings
from app.main import app
from app.models import PremiumPayment, SeatWatch, User
from app.payments import Razorpay, set_razorpay
from app.timeutil import now_ist

KEY_ID, SECRET, HOOK = "rzp_test_abc123", "test-secret-xyz", "hook-secret-123"


def sig(secret, message: bytes) -> str:
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


class FakeRazorpayAPI:
    """Razorpay's orders/payments/capture endpoints, under the test's control."""

    def __init__(self):
        self.orders = {}
        self.payments = {}
        self.captures = []
        self.n = 0

    def handler(self, req: httpx.Request):
        assert req.headers["authorization"].startswith("Basic ")
        path = req.url.path
        if req.method == "POST" and path == "/v1/orders":
            body = json.loads(req.content)
            self.n += 1
            order = {"id": f"order_T{self.n}", "amount": body["amount"], "currency": body["currency"]}
            self.orders[order["id"]] = order
            return httpx.Response(200, json=order)
        if req.method == "GET" and path.startswith("/v1/payments/"):
            pay = self.payments.get(path.rsplit("/", 1)[1])
            return httpx.Response(200, json=pay) if pay else httpx.Response(404, json={"error": {"description": "no"}})
        if req.method == "POST" and path.endswith("/capture"):
            pid = path.split("/")[3]
            self.captures.append(pid)
            self.payments[pid] = {**self.payments[pid], "status": "captured"}
            return httpx.Response(200, json=self.payments[pid])
        return httpx.Response(404)

    def pay(self, order_id, status="captured", amount=None, pid="pay_T1"):
        o = self.orders[order_id]
        self.payments[pid] = {"id": pid, "order_id": order_id, "amount": amount or o["amount"],
                              "currency": "INR", "status": status}
        return pid


@pytest.fixture
def rzp(monkeypatch, fake, sender):
    monkeypatch.setattr(settings, "razorpay_key_id", KEY_ID)
    monkeypatch.setattr(settings, "razorpay_key_secret", SECRET)
    monkeypatch.setattr(settings, "razorpay_webhook_secret", HOOK)
    api = FakeRazorpayAPI()
    set_razorpay(Razorpay(httpx.AsyncClient(transport=httpx.MockTransport(api.handler))))
    yield api
    set_razorpay(Razorpay())


def client(email="asha@example.com"):
    c = TestClient(app)
    c.__enter__()
    c.post("/api/auth/register", json={"name": "Asha", "email": email, "password": "popcorn-2026"})
    return c


def verify_body(order_id, pid, secret=SECRET):
    return {"razorpay_order_id": order_id, "razorpay_payment_id": pid,
            "razorpay_signature": sig(secret, f"{order_id}|{pid}".encode())}


def test_paying_unlocks_premium_for_the_configured_days(rzp):
    c = client()
    try:
        st = c.get("/api/premium").json()
        assert st == {"premium": False, "premium_until": None, "granted": False, "can_pay": True,
                      "price_inr": settings.premium_price_inr, "days": settings.premium_days}
        assert c.get("/api/seat-shows?movie=MV1&venue=1&day=2026-12-20").status_code == 403
        order = c.post("/api/premium/order").json()
        assert order["key_id"] == KEY_ID and order["amount"] == settings.premium_price_inr * 100
        assert SECRET not in json.dumps(order) and SECRET not in json.dumps(st)   # never sent to the browser
        pid = rzp.pay(order["order_id"])
        done = c.post("/api/premium/verify", json=verify_body(order["order_id"], pid)).json()
        assert done["premium"] and c.get("/api/auth/me").json()["premium"] is True
        until = now_ist() + timedelta(days=settings.premium_days)
        with Session(db.engine) as s:
            u = s.exec(select(User)).one()
            assert abs((u.premium_until - until).total_seconds()) < 60
            assert s.exec(select(PremiumPayment)).one().status == "paid"
    finally:
        c.__exit__(None, None, None)


def test_bad_signature_wrong_payment_and_someone_elses_order_are_refused(rzp):
    asha, ravi = client(), client("ravi@example.com")
    try:
        order = asha.post("/api/premium/order").json()
        pid = rzp.pay(order["order_id"])
        assert asha.post("/api/premium/verify", json=verify_body(order["order_id"], pid, secret="guess")).status_code == 400
        assert ravi.post("/api/premium/verify", json=verify_body(order["order_id"], pid)).status_code == 404
        cheap = rzp.pay(order["order_id"], amount=100, pid="pay_cheap")              # paid ₹1 instead
        assert asha.post("/api/premium/verify", json=verify_body(order["order_id"], cheap)).status_code == 400
        other = asha.post("/api/premium/order").json()
        wrong = rzp.pay(other["order_id"], pid="pay_other")                          # a different order's payment
        assert asha.post("/api/premium/verify", json=verify_body(order["order_id"], wrong)).status_code == 400
        assert asha.get("/api/auth/me").json()["premium"] is False
    finally:
        for c in (asha, ravi):
            c.__exit__(None, None, None)


def test_authorised_payment_is_captured_before_premium(rzp):
    c = client()
    try:
        order = c.post("/api/premium/order").json()
        pid = rzp.pay(order["order_id"], status="authorized")
        assert c.post("/api/premium/verify", json=verify_body(order["order_id"], pid)).json()["premium"]
        assert rzp.captures == [pid]
    finally:
        c.__exit__(None, None, None)


def test_verify_and_webhook_together_credit_once(rzp):
    c = client()
    try:
        order = c.post("/api/premium/order").json()
        pid = rzp.pay(order["order_id"])
        event = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {
            "id": pid, "order_id": order["order_id"], "amount": order["amount"], "currency": "INR",
            "status": "captured"}}}}).encode()
        r = c.post("/api/premium/webhook", content=event, headers={"x-razorpay-signature": sig(HOOK, event)})
        assert r.json() == {"ok": True}
        c.post("/api/premium/verify", json=verify_body(order["order_id"], pid))
        c.post("/api/premium/webhook", content=event, headers={"x-razorpay-signature": sig(HOOK, event)})
        with Session(db.engine) as s:
            u = s.exec(select(User)).one()
            days = (u.premium_until - now_ist()).total_seconds() / 86400
        assert settings.premium_days - 1 < days <= settings.premium_days   # +30 days once, not 60 or 90
    finally:
        c.__exit__(None, None, None)


def test_webhook_rejects_bad_signatures_and_ignores_unknown_or_short_payments(rzp):
    c = client()
    try:
        order = c.post("/api/premium/order").json()

        def send(entity, signature=None):
            body = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": entity}}}).encode()
            return c.post("/api/premium/webhook", content=body,
                          headers={"x-razorpay-signature": signature if signature is not None else sig(HOOK, body)})

        good = {"id": "pay_W", "order_id": order["order_id"], "amount": order["amount"], "currency": "INR",
                "status": "captured"}
        assert send(good, signature="nope").status_code == 400
        assert send(good, signature="").status_code == 400
        assert send({**good, "order_id": "order_unknown"}).json()["ignored"] == "unknown order"
        assert send({**good, "amount": 100}).json()["ignored"] == "amount mismatch"
        assert c.get("/api/auth/me").json()["premium"] is False
    finally:
        c.__exit__(None, None, None)


def test_without_keys_paying_is_switched_off(fake, sender, monkeypatch):
    monkeypatch.setattr(settings, "razorpay_key_id", "")
    monkeypatch.setattr(settings, "razorpay_key_secret", "")
    c = client()
    try:
        assert c.get("/api/premium").json()["can_pay"] is False
        assert c.post("/api/premium/order").status_code == 503
        body = verify_body("order_X", "pay_X", secret="")          # an empty-key signature must not work
        assert c.post("/api/premium/verify", json=body).status_code == 503
    finally:
        c.__exit__(None, None, None)


def test_expired_premium_stops_seat_alerts(fake, sender):
    from app.seats import SeatChecker
    c = client()
    try:
        with Session(db.engine) as s:
            u = s.exec(select(User)).one()
            u.premium_until = now_ist() - timedelta(minutes=1)        # just ran out
            s.add(u)
            s.add(SeatWatch(user_id=u.id, city_code="chennai", movie_id="MV1", movie_name="Train", venue_id="1",
                            venue_name="PVR", session_id="9", show_datetime=now_ist() + timedelta(days=1),
                            format="2D"))
            s.commit()
        asyncio.run(SeatChecker().run())
        w = c.get("/api/seat-watches").json()[0]
        assert not w["active"] and w["status"] == "stopped" and "Premium ended" in w["last_error"]
    finally:
        c.__exit__(None, None, None)


def test_wrong_keys_show_a_plain_message_not_razorpays_error(fake, sender, monkeypatch):
    monkeypatch.setattr(settings, "razorpay_key_id", KEY_ID)
    monkeypatch.setattr(settings, "razorpay_key_secret", "wrong")
    set_razorpay(Razorpay(httpx.AsyncClient(transport=httpx.MockTransport(
        lambda req: httpx.Response(401, json={"error": {"description": "Authentication failed"}})))))
    c = client()
    try:
        r = c.post("/api/premium/order")
        assert r.status_code == 503
        assert "temporarily unavailable" in r.json()["detail"] and "Authentication" not in r.json()["detail"]
    finally:
        c.__exit__(None, None, None)
        set_razorpay(Razorpay())
