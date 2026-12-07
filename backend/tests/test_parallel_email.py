"""Alert emails go out together (capped), so a popular show's followers hear within seconds."""

import asyncio
import time

from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import db
from app.main import app
from app.models import NotificationLog
from app.notify import email as email_mod
from app.notify.email import EmailMessage
from app.notify.service import Mail, send_many
from app.scheduler import Poller, subject_key
from app.sources.base import WatchSpec


class SlowSender:
    """Takes 0.2 s per email and records how many were in flight at once."""

    def __init__(self, fail_for=()):
        self.sent, self.now, self.peak, self.fail_for = [], 0, 0, set(fail_for)

    async def send(self, msg: EmailMessage):
        self.now += 1
        self.peak = max(self.peak, self.now)
        try:
            await asyncio.sleep(0.2)
            if msg.to[0] in self.fail_for:
                raise RuntimeError("mailbox full")
            self.sent.append(msg)
        finally:
            self.now -= 1


def _mails(n):
    return [Mail("digest", EmailMessage(f"s{i}", "<p>x</p>", "x", [f"p{i}@example.com"])) for i in range(n)]


def test_emails_are_sent_together_within_the_cap():
    slow = SlowSender()
    email_mod.set_sender(slow)
    try:
        t = time.perf_counter()
        logs = asyncio.run(send_many(_mails(25), limit=10))
        took = time.perf_counter() - t
    finally:
        email_mod.set_sender(None)
    assert len(slow.sent) == 25 and all(l.status == "sent" for l in logs)
    assert slow.peak == 10                    # never more than 10 at once
    assert took < 1.0                         # 3 rounds of 0.2 s, not 25 x 0.2 s = 5 s


def test_one_failing_email_does_not_stop_the_others():
    slow = SlowSender(fail_for={"p3@example.com"})
    email_mod.set_sender(slow)
    try:
        logs = asyncio.run(send_many(_mails(6)))
    finally:
        email_mod.set_sender(None)
    assert sorted(l.status for l in logs) == ["failed"] + ["sent"] * 5
    with Session(db.engine) as s:
        failed = s.exec(select(NotificationLog).where(NotificationLog.status == "failed")).one()
        assert "mailbox full" in failed.error


def test_everyone_following_a_show_is_emailed_together(fake):
    slow = SlowSender()
    clients = []
    try:
        for i in range(6):
            c = TestClient(app)
            c.__enter__()
            c.post("/api/auth/register", json={"name": f"User {i}", "email": f"u{i}@example.com",
                                               "password": "popcorn-2026"})
            c.post("/api/watches", json={"source": "fake", "city_code": "MUMBAI", "movie_query": "Dune",
                                         "movie_id": "FAKE-DUNE3"})
            clients.append(c)
        email_mod.set_sender(slow)            # welcome emails above went to the default sender
        key = subject_key("fake", WatchSpec(city_code="MUMBAI", movie_query="Dune", movie_id="FAKE-DUNE3",
                                            stop_when_open=True))
        t = time.perf_counter()
        results = asyncio.run(Poller().check_subject(key))
        took = time.perf_counter() - t
        assert len(results) == 6 and all(r.ok for r in results.values())
        assert sorted(m.to[0] for m in slow.sent) == [f"u{i}@example.com" for i in range(6)]
        assert slow.peak == 6 and took < 0.8  # all six together, not 6 x 0.2 s one by one
    finally:
        email_mod.set_sender(None)
        for c in clients:
            c.__exit__(None, None, None)
