"""Retries and error messages of the shared HTTP helper, with a fake session."""
import pytest

from routing.clients import http
from routing.errors import RateLimitError, ServiceError


class FakeResponse:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body

    def json(self):
        return self._body


@pytest.fixture
def replies(monkeypatch):
    """Queue up replies. `replies.calls` counts the requests that were made."""

    class Session:
        def __init__(self):
            self.queue, self.calls = [], 0

        def get(self, url, **kwargs):
            self.calls += 1
            return self.queue.pop(0)

    session = Session()
    monkeypatch.setattr(http, "_session", session)
    monkeypatch.setattr(http.time, "sleep", lambda seconds: None)
    return session


LIMIT = {"error": True, "reason": "Daily API request limit exceeded."}


def test_rate_limit_reason_is_logged_and_not_retried(replies, caplog):
    replies.queue = [FakeResponse(429, LIMIT)]
    with pytest.raises(RateLimitError):
        http.get_json("http://x", what="Weather service", retry_rate_limit=False)
    assert replies.calls == 1
    assert "Daily API request limit exceeded." in caplog.text


def test_rate_limit_is_retried_by_default(replies):
    replies.queue = [FakeResponse(429, LIMIT), FakeResponse(200, {"ok": 1})]
    assert http.get_json("http://x") == {"ok": 1}


def test_server_errors_are_retried_then_reported(replies):
    replies.queue = [FakeResponse(503, {})] * 3
    with pytest.raises(ServiceError) as caught:
        http.get_json("http://x", what="Weather service")
    assert replies.calls == 3
    assert "HTTP 503" in caught.value.message
    assert not isinstance(caught.value, RateLimitError)


def test_other_errors_fail_at_once_with_the_reason(replies):
    replies.queue = [FakeResponse(400, {"reason": "Bad latitude"})]
    with pytest.raises(ServiceError, match="Bad latitude"):
        http.get_json("http://x")
    assert replies.calls == 1
