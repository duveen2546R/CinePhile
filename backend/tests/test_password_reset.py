"""Forgot password: emailed single-use links, same answer for unknown emails."""

import re

from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import auth, db
from app.main import app
from app.models import AuthSession, NotificationLog, PasswordReset

ASHA = {"name": "Asha Rao", "email": "asha@example.com", "password": "popcorn-2026"}


def _token(msg) -> str:
    return re.search(r"#reset=([A-Za-z0-9_-]+)", msg.text).group(1)


def setup_function():
    auth._FAILS.clear()


def test_forgot_sends_a_link_that_sets_a_new_password(fake, sender):
    with TestClient(app) as c, TestClient(app) as other_browser:
        c.post("/api/auth/register", json=ASHA)
        other_browser.post("/api/auth/login", json=ASHA)
        c.post("/api/auth/logout")
        sender.sent.clear()

        r = c.post("/api/auth/forgot", json={"email": " Asha@Example.com "})
        assert r.status_code == 200 and "If an account uses that email" in r.json()["message"]
        assert len(sender.sent) == 1
        mail = sender.sent[0]
        assert mail.to == ["asha@example.com"] and "Reset" in mail.subject
        token = _token(mail)
        assert token in mail.html and "/#reset=" in mail.text

        r = c.post("/api/auth/reset", json={"token": token, "password": "new-popcorn-2026"})
        assert r.status_code == 200 and r.json()["email"] == "asha@example.com"
        assert c.get("/api/auth/me").status_code == 200          # signed in here
        assert other_browser.get("/api/auth/me").status_code == 401  # signed out elsewhere

        c.post("/api/auth/logout")
        assert c.post("/api/auth/login", json=ASHA).status_code == 401
        assert c.post("/api/auth/login", json={**ASHA, "password": "new-popcorn-2026"}).status_code == 200

        # single use
        again = c.post("/api/auth/reset", json={"token": token, "password": "third-password-1"})
        assert again.status_code == 400 and "expired or was already used" in again.json()["detail"]

    with Session(db.engine) as s:
        log = s.exec(select(NotificationLog).where(NotificationLog.kind == "password_reset")).one()
        assert log.status == "sent"
        row = s.exec(select(PasswordReset)).one()
        assert row.used_at is not None and row.token_hash != token  # only a hash is stored


def test_unknown_email_gets_the_same_answer_and_no_mail(fake, sender):
    with TestClient(app) as c:
        c.post("/api/auth/register", json=ASHA)
        sender.sent.clear()
        known = c.post("/api/auth/forgot", json={"email": "asha@example.com"}).json()
        unknown = c.post("/api/auth/forgot", json={"email": "nobody@example.com"}).json()
        assert known == unknown
        assert [m.to for m in sender.sent] == [["asha@example.com"]]
        assert c.post("/api/auth/forgot", json={"email": "not-an-email"}).status_code == 422


def test_reset_emails_are_rate_limited(fake, sender):
    with TestClient(app) as c:
        c.post("/api/auth/register", json=ASHA)
        sender.sent.clear()
        for _ in range(3):
            assert c.post("/api/auth/forgot", json={"email": "asha@example.com"}).status_code == 200
        assert len(sender.sent) == 1  # one email a minute
        for _ in range(5):
            c.post("/api/auth/forgot", json={"email": "asha@example.com"})
        assert c.post("/api/auth/forgot", json={"email": "asha@example.com"}).status_code == 429


def test_bad_expired_and_short_passwords_are_refused(fake, sender):
    from datetime import timedelta
    from app.timeutil import now_ist

    with TestClient(app) as c:
        c.post("/api/auth/register", json=ASHA)
        sender.sent.clear()
        c.post("/api/auth/forgot", json={"email": "asha@example.com"})
        token = _token(sender.sent[0])
        assert c.post("/api/auth/reset", json={"token": token, "password": "short"}).status_code == 422
        assert c.post("/api/auth/reset", json={"token": "x" * 43, "password": "long-enough-1"}).status_code == 400
        with Session(db.engine) as s:
            row = s.exec(select(PasswordReset)).one()
            row.expires_at = now_ist() - timedelta(minutes=1)
            s.add(row)
            s.commit()
        assert c.post("/api/auth/reset", json={"token": token, "password": "long-enough-1"}).status_code == 400
        assert c.post("/api/auth/login", json=ASHA).status_code == 200  # old password still works
