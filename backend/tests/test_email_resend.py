import json

import httpx
import pytest

from app.notify.email import EmailMessage, ResendEmailSender

MSG = EmailMessage("🎟️ Bookings open: Dune", "<p>Book <a href='https://x'>now</a></p>", "Book now https://x",
                   ["a@example.com", "b@example.com"])


def _sender(handler, name="Cinephile Alerts"):
    return ResendEmailSender("re_test", "alerts@example.com", name,
                             client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


async def test_resend_request_shape_one_email_per_recipient():
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json={"id": "abc"})

    await _sender(handler).send(MSG)
    assert [str(r.url) for r in seen] == ["https://api.resend.com/emails"] * 2
    assert seen[0].headers["authorization"] == "Bearer re_test"
    bodies = [json.loads(r.content) for r in seen]
    assert [b["to"] for b in bodies] == [["a@example.com"], ["b@example.com"]]
    assert bodies[0]["from"] == "Cinephile Alerts <alerts@example.com>"
    assert bodies[0]["subject"] == MSG.subject and bodies[0]["html"] == MSG.html and bodies[0]["text"] == MSG.text


@pytest.mark.parametrize("status,body,expect", [
    (403, '{"statusCode":403,"message":"You can only send testing emails to your own email address (x@y.z)."}', "verify a domain"),
    (403, '{"statusCode":403,"message":"The example.com domain is not verified. Please, add and verify your domain"}', "isn't verified"),
    (401, '{"statusCode":401,"message":"API key is invalid","name":"validation_error"}', "RESEND_API_KEY"),
])
async def test_resend_errors_are_explained_and_not_retried(status, body, expect):
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(status, text=body)

    with pytest.raises(RuntimeError) as ei:
        await _sender(handler).send(EmailMessage("s", "<p>h</p>", "t", ["to@example.com"]))
    assert expect in str(ei.value) and len(calls) == 1


async def test_rate_limit_is_retried():
    replies = iter([httpx.Response(429, text="rate limit"), httpx.Response(200, json={"id": "x"})])
    await _sender(lambda req: next(replies)).send(EmailMessage("s", "h", "t", ["to@example.com"]))
