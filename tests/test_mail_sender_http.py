"""GraphMailSender against a fake Graph: what is retried, and what is never sent twice.

`sendMail` is not idempotent. A 429 means Graph did not take the message, so
waiting and sending again is right. A 503 or a timeout may come after Graph
took it, so the sender reports instead of repeating — and says, for a timeout,
that the student may already have it.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import httpx

from app.notifications.message import NotificationMessage
from app.notifications.sender import GraphMailSender

MESSAGE = NotificationMessage(
    to_address="student@example.org",
    from_address="helpdesk@mvsu.edu",
    reply_to="",
    subject="Your account",
    body_text="hi",
    body_html="<p>hi</p>",
)


def _sender(*answers, sleeps=None):
    requests: list[httpx.Request] = []
    queue = list(answers)

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    sender = GraphMailSender(
        "tenant", "client", "secret",
        transport=httpx.MockTransport(handler),
        sleep=(sleeps.append if sleeps is not None else (lambda _s: None)),
    )
    sender._access_token = MagicMock(return_value="token")  # type: ignore[method-assign]
    return sender, requests


def test_a_send_goes_to_the_mailbox_url() -> None:
    sender, requests = _sender(httpx.Response(202))
    assert sender.send(MESSAGE).sent
    assert requests[0].url.path == "/v1.0/users/helpdesk@mvsu.edu/sendMail"


def test_throttling_is_waited_out_and_the_message_sent_once() -> None:
    sleeps: list = []
    sender, requests = _sender(
        httpx.Response(429, headers={"Retry-After": "4"}), httpx.Response(202), sleeps=sleeps
    )
    assert sender.send(MESSAGE).sent
    assert sleeps == [4.0]
    assert len(requests) == 2


def test_a_503_is_reported_not_repeated() -> None:
    sender, requests = _sender(
        httpx.Response(503, json={"error": {"code": "ServiceUnavailable", "message": "try later"}})
    )
    result = sender.send(MESSAGE)
    assert not result.sent and not result.uncertain
    assert "ServiceUnavailable" in result.detail
    assert len(requests) == 1


def test_a_timeout_says_the_message_may_have_been_delivered() -> None:
    sender, requests = _sender(httpx.ReadTimeout("slow"), httpx.Response(202))
    result = sender.send(MESSAGE)
    assert not result.sent and result.uncertain
    assert "may have been delivered" in result.detail
    assert "Sent Items in helpdesk@mvsu.edu" in result.detail
    assert len(requests) == 1, "a timed-out sendMail was sent a second time"


def test_a_mailbox_address_cannot_change_the_request_path() -> None:
    odd = NotificationMessage(**{**MESSAGE.__dict__, "from_address": "help/../desk?x=1@mvsu.edu"})
    sender, requests = _sender(httpx.Response(202))
    sender.send(odd)
    raw = requests[0].url.raw_path.decode()
    # The address is one encoded path segment on the wire: no "/" or "?" of its
    # own, so it cannot climb out of /users/{mailbox} or start a query string.
    assert raw.startswith("/v1.0/users/help%2F..%2Fdesk%3Fx%3D1@mvsu.edu/sendMail")
    assert "?" not in raw
