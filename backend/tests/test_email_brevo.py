import json

import httpx
import pytest

from app.notify.email import BrevoEmailSender, EmailMessage, EmailNotConfigured

MSG = EmailMessage("Bookings open: Dune", "<p>Book <a href='https://x'>now</a></p>", "Book now https://x",
                   ["a@example.com", "b@example.com"])


def _sender(handler, key="brevo-test-key", address="alerts@example.com"):
    return BrevoEmailSender(key, address, "Cinephile Alerts",
                            client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


async def test_brevo_request_shape_one_email_per_recipient():
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(201, json={"messageId": "<accepted@example.com>"})

    await _sender(handler).send(MSG)
    assert [str(r.url) for r in seen] == ["https://api.brevo.com/v3/smtp/email"] * 2
    assert seen[0].headers["api-key"] == "brevo-test-key"
    assert "authorization" not in seen[0].headers
    bodies = [json.loads(r.content) for r in seen]
    assert [b["to"] for b in bodies] == [[{"email": "a@example.com"}], [{"email": "b@example.com"}]]
    assert bodies[0]["sender"] == {"name": "Cinephile Alerts", "email": "alerts@example.com"}
    assert bodies[0]["subject"] == MSG.subject
    assert bodies[0]["htmlContent"] == MSG.html and bodies[0]["textContent"] == MSG.text


@pytest.mark.parametrize("status,body,expect", [
    (401, {"code": "unauthorized", "message": "Key not found"}, "BREVO_API_KEY"),
    (400, {"code": "invalid_parameter", "message": "sender is not valid"}, "verify it"),
    (403, {"message": "Your transactional account is not activated"}, "account activation"),
    (403, {"message": "Your account is suspended"}, "account activation"),
    (401, {"message": "We detected an unrecognised IP address"}, "Authorized IPs"),
    (402, {"message": "Not enough credits"}, "credits"),
])
async def test_configuration_errors_are_explained_without_retries(status, body, expect):
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(status, json=body)

    with pytest.raises(RuntimeError, match=expect):
        await _sender(handler).send(MSG)
    assert len(calls) == 1


@pytest.mark.parametrize("status", [429, 500, 503])
async def test_transient_failure_is_retried_with_retry_after(status, monkeypatch):
    sleeps, calls = [], []

    async def sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr("app.notify.email.asyncio.sleep", sleep)

    def handler(req):
        calls.append(req)
        if len(calls) == 1:
            return httpx.Response(status, text="temporarily unavailable", headers={"retry-after": "4"})
        return httpx.Response(201, json={"messageId": "<accepted@example.com>"})

    await _sender(handler).send(EmailMessage("s", "h", "t", ["a@example.com"]))
    assert len(calls) == 2 and sleeps == [4]


async def test_network_failure_is_retried_and_exhaustion_does_not_sleep_again(monkeypatch):
    sleeps, calls = [], []

    async def sleep(delay):
        sleeps.append(delay)

    def handler(req):
        calls.append(req)
        raise httpx.ConnectError("connection unavailable", request=req)

    monkeypatch.setattr("app.notify.email.asyncio.sleep", sleep)
    with pytest.raises(httpx.ConnectError):
        await _sender(handler).send(MSG)
    assert len(calls) == 3 and sleeps == [1.5, 3]


@pytest.mark.parametrize("body", [b'{}', b'not json', b'[]', b'{"messageId":""}'])
async def test_success_requires_a_provider_receipt_and_is_not_repeated(body):
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(201, content=body)

    with pytest.raises(RuntimeError, match="messageId"):
        await _sender(handler).send(MSG)
    assert len(calls) == 1


@pytest.mark.parametrize("key,address", [("", "alerts@example.com"), ("key", ""), ("key", "onboarding@resend.dev")])
async def test_missing_configuration_or_old_test_sender_never_calls_provider(key, address):
    calls = []
    sender = _sender(lambda req: calls.append(req), key=key, address=address)
    assert not sender.configured()
    with pytest.raises(EmailNotConfigured):
        await sender.send(MSG)
    assert calls == []


async def test_empty_recipient_list_is_rejected():
    sender = _sender(lambda req: pytest.fail("must not call the provider"))
    with pytest.raises(ValueError, match="no recipients"):
        await sender.send(EmailMessage("s", "h", "t"))


def test_tickets_opened_email_names_the_theatre():
    from datetime import datetime
    from app.models import ShowEvent
    from app.notify.email import render_digest
    ev = ShowEvent(id=1, dedupe_key="k", user_id=1, kind="booking_opened", source="district", city_code="chennai",
                   movie_id="MV207332", movie_name="Dune: Part Three", venue_id="1022274",
                   venue_name="PVR Palazzo, The Nexus Vijaya Mall, Chennai", show_datetime=datetime(2026, 12, 16),
                   booking_url="https://www.district.in/x", confidence="confirmed")
    msg = render_digest([ev], ["a@example.com"], "Chennai")
    assert "at PVR Palazzo, The Nexus Vijaya Mall, Chennai" in msg.subject
    assert "PVR Palazzo, The Nexus Vijaya Mall, Chennai" in msg.html and "PVR Palazzo" in msg.text
