"""Tests for crm/http.py (C0).

All tests use a fake transport — no network calls are made.
The planted token 'pat-eu1-PLANTED-0000' must never appear in str(), repr()
or stderr output of any exception, the client, or CrmResponse.
"""

from __future__ import annotations

import contextlib
from typing import Any
from unittest.mock import patch

import pytest

from crm.http import (
    MAX_REPLY_BYTES,
    CrmHttp,
    CrmHttpError,
    CrmResponse,
    hubspot_token,
)

PLANTED_TOKEN = "pat-eu1-PLANTED-0000"


# ---------------------------------------------------------------------------
# Fake transport helpers
# ---------------------------------------------------------------------------


def _make_transport(replies: list[tuple[int, dict[str, str], bytes]]):
    """Return a transport that yields successive (status, headers, body) tuples."""
    calls: list[Any] = []

    def transport(req, timeout, max_bytes):
        calls.append(req)
        if not replies:
            raise AssertionError("transport called more times than expected")
        status, headers, body = replies.pop(0)
        return status, headers, body

    transport.calls = calls  # type: ignore[attr-defined]
    return transport


def _network_error_transport(exc_type=OSError):
    """Return a transport that always raises a CrmHttpError (simulating a network error)."""
    from crm.http import CrmHttpError

    calls = []

    def transport(req, timeout, max_bytes):
        calls.append(req)
        raise CrmHttpError("network error: OSError")

    transport.calls = calls  # type: ignore[attr-defined]
    return transport


def _ok_json(obj: Any) -> tuple[int, dict[str, str], bytes]:
    import json

    return 200, {"content-type": "application/json"}, json.dumps(obj).encode()


def _status_json(status: int, obj: Any) -> tuple[int, dict[str, str], bytes]:
    import json

    return status, {"content-type": "application/json"}, json.dumps(obj).encode()


def _status_empty(
    status: int, extra_headers: dict[str, str] | None = None
) -> tuple[int, dict[str, str], bytes]:
    headers: dict[str, str] = {"content-type": "application/json"}
    if extra_headers:
        headers.update(extra_headers)
    return status, headers, b""


def _client(replies: list, *, sleep=None, retries: int = 2):
    slept: list[float] = []
    if sleep is None:

        def sleep(s):
            slept.append(s)

    t = _make_transport(replies)
    client = CrmHttp(PLANTED_TOKEN, transport=t, sleep=sleep, retries=retries)
    return client, t, slept


# ---------------------------------------------------------------------------
# 1. Bearer header, Content-Type, body round-trip
# ---------------------------------------------------------------------------


class TestHeaders:
    def test_get_bearer_header(self):
        reply = _ok_json({"data": 1})
        t = _make_transport([reply])
        client = CrmHttp(PLANTED_TOKEN, transport=t, sleep=lambda s: None)
        client.get("/crm/v3/objects/deals")
        assert len(t.calls) == 1
        req = t.calls[0]
        assert req.get_header("Authorization") == f"Bearer {PLANTED_TOKEN}"

    def test_get_content_type(self):
        reply = _ok_json({"data": 1})
        t = _make_transport([reply])
        client = CrmHttp(PLANTED_TOKEN, transport=t, sleep=lambda s: None)
        client.get("/crm/v3/objects/deals")
        req = t.calls[0]
        assert req.get_header("Content-type") == "application/json"

    def test_post_body_round_trips(self):
        import json

        reply = _ok_json({"id": "123"})
        t = _make_transport([reply])
        client = CrmHttp(PLANTED_TOKEN, transport=t, sleep=lambda s: None)
        payload = {"properties": {"dealname": "Test deal", "amount": "5000"}}
        client.post("/crm/v3/objects/deals", payload)
        req = t.calls[0]
        sent = json.loads(req.data)
        assert sent == payload

    def test_post_bearer_header(self):
        reply = _ok_json({"id": "abc"})
        t = _make_transport([reply])
        client = CrmHttp(PLANTED_TOKEN, transport=t, sleep=lambda s: None)
        client.post("/crm/v3/objects/deals", {"foo": "bar"})
        req = t.calls[0]
        assert req.get_header("Authorization") == f"Bearer {PLANTED_TOKEN}"

    def test_patch_bearer_and_content_type(self):
        import json

        reply = _ok_json({"id": "abc"})
        t = _make_transport([reply])
        client = CrmHttp(PLANTED_TOKEN, transport=t, sleep=lambda s: None)
        client.patch("/crm/v3/objects/deals/123", {"properties": {"amount": "9000"}})
        req = t.calls[0]
        assert req.get_header("Authorization") == f"Bearer {PLANTED_TOKEN}"
        assert req.get_header("Content-type") == "application/json"
        sent = json.loads(req.data)
        assert sent == {"properties": {"amount": "9000"}}


# ---------------------------------------------------------------------------
# 2. Host / scheme / redirect guards — refused before transport is called
# ---------------------------------------------------------------------------


class TestGuards:
    def test_non_allowlisted_host_refused(self):
        called = []

        def transport(req, timeout, max_bytes):
            called.append(req)
            return 200, {}, b"{}"

        client = CrmHttp(PLANTED_TOKEN, transport=transport, sleep=lambda s: None)
        # Manually build a URL with wrong host to test _send, but _build_url also guards
        with pytest.raises(CrmHttpError) as exc_info:
            # We can test via post to a path — _build_url uses _BASE_URL so host is always
            # api.hubapi.com unless we patch _BASE_URL.  Test _send directly.
            client._send("GET", "https://evil.example.com/api", None)
        assert not called
        assert PLANTED_TOKEN not in str(exc_info.value)
        assert PLANTED_TOKEN not in repr(exc_info.value)

    def test_http_url_refused(self):
        called = []

        def transport(req, timeout, max_bytes):
            called.append(req)
            return 200, {}, b"{}"

        client = CrmHttp(PLANTED_TOKEN, transport=transport, sleep=lambda s: None)
        with pytest.raises(CrmHttpError):
            client._send("GET", "http://api.hubapi.com/crm/v3/objects/deals", None)
        assert not called

    def test_redirect_refused_before_transport(self):
        """3xx replies are refused; since the transport returns them we check that the
        error is raised and the caller never gets a CrmResponse."""
        t = _make_transport([_status_empty(301, {"location": "https://api.hubapi.com/other"})])
        client = CrmHttp(PLANTED_TOKEN, transport=t, sleep=lambda s: None, retries=0)
        with pytest.raises(CrmHttpError) as exc_info:
            client.get("/crm/v3/objects/deals")
        assert exc_info.value.status == 301
        assert PLANTED_TOKEN not in str(exc_info.value)

    def test_redirect_not_retried_at_retries_2(self):
        """A 3xx reply must produce exactly one transport call even when retries=2.

        This guards against the regression where any CrmHttpError from _send was
        caught and retried — including the redirect refusal.
        """
        t = _make_transport([_status_empty(302, {"location": "https://api.hubapi.com/other"})])
        client = CrmHttp(PLANTED_TOKEN, transport=t, sleep=lambda s: None, retries=2)
        with pytest.raises(CrmHttpError) as exc_info:
            client.get("/crm/v3/objects/deals")
        assert exc_info.value.status == 302
        # Exactly one transport call — the redirect must NOT be retried.
        assert len(t.calls) == 1

    def test_path_without_slash_refused(self):
        called = []

        def transport(req, timeout, max_bytes):
            called.append(req)
            return 200, {}, b"{}"

        client = CrmHttp(PLANTED_TOKEN, transport=transport, sleep=lambda s: None)
        with pytest.raises(CrmHttpError):
            client.get("crm/v3/objects/deals")  # no leading /
        assert not called


# ---------------------------------------------------------------------------
# 3. Retry behaviour
# ---------------------------------------------------------------------------


class TestRetry:
    def test_get_retried_on_429_with_retry_after(self):
        slept: list[float] = []
        replies = [
            _status_empty(429, {"retry-after": "3"}),
            _ok_json({"data": "ok"}),
        ]
        t = _make_transport(replies)
        client = CrmHttp(PLANTED_TOKEN, transport=t, sleep=slept.append, retries=2)
        resp = client.get("/crm/v3/objects/deals")
        assert resp.status == 200
        assert len(t.calls) == 2
        assert 3.0 in slept

    def test_get_retried_on_503(self):
        slept: list[float] = []
        replies = [
            _status_empty(503),
            _ok_json({"data": "ok"}),
        ]
        t = _make_transport(replies)
        client = CrmHttp(PLANTED_TOKEN, transport=t, sleep=slept.append, retries=2)
        resp = client.get("/crm/v3/objects/deals")
        assert resp.status == 200
        assert len(t.calls) == 2

    def test_get_retried_on_network_error(self):
        slept: list[float] = []
        attempt = 0
        calls: list[Any] = []

        def transport(req, timeout, max_bytes):
            calls.append(req)
            nonlocal attempt
            attempt += 1
            if attempt <= 1:
                raise CrmHttpError("network error: OSError")
            return 200, {"content-type": "application/json"}, b'{"data":"ok"}'

        client = CrmHttp(PLANTED_TOKEN, transport=transport, sleep=slept.append, retries=2)
        resp = client.get("/crm/v3/objects/deals")
        assert resp.status == 200
        assert len(calls) == 2

    def test_get_retried_at_most_twice(self):
        slept: list[float] = []
        replies = [
            _status_empty(503),
            _status_empty(503),
            _ok_json({"data": "third time lucky"}),
        ]
        t = _make_transport(replies)
        client = CrmHttp(PLANTED_TOKEN, transport=t, sleep=slept.append, retries=2)
        resp = client.get("/crm/v3/objects/deals")
        assert resp.status == 200
        assert len(t.calls) == 3

    def test_get_does_not_retry_more_than_twice(self):
        slept: list[float] = []
        replies = [
            _status_empty(503),
            _status_empty(503),
            _status_empty(503),
        ]
        t = _make_transport(replies)
        client = CrmHttp(PLANTED_TOKEN, transport=t, sleep=slept.append, retries=2)
        resp = client.get("/crm/v3/objects/deals")
        assert resp.status == 503
        assert len(t.calls) == 3

    def test_post_never_retried_on_503(self):
        slept: list[float] = []
        replies = [_status_empty(503)]
        t = _make_transport(replies)
        client = CrmHttp(PLANTED_TOKEN, transport=t, sleep=slept.append, retries=2)
        resp = client.post("/crm/v3/objects/deals", {"foo": "bar"})
        assert resp.status == 503
        assert len(t.calls) == 1  # exactly one call; no retry
        assert slept == []

    def test_get_network_error_all_retries_exhausted_raises(self):
        slept: list[float] = []

        def transport(req, timeout, max_bytes):
            raise CrmHttpError("network error: OSError")

        client = CrmHttp(PLANTED_TOKEN, transport=transport, sleep=slept.append, retries=2)
        with pytest.raises(CrmHttpError):
            client.get("/crm/v3/objects/deals")
        # 3 total attempts (original + 2 retries)
        assert len(slept) == 2

    def test_retry_after_capped_at_10(self):
        slept: list[float] = []
        replies = [
            _status_empty(429, {"retry-after": "60"}),
            _ok_json({"data": "ok"}),
        ]
        t = _make_transport(replies)
        client = CrmHttp(PLANTED_TOKEN, transport=t, sleep=slept.append, retries=2)
        client.get("/crm/v3/objects/deals")
        assert 10.0 in slept
        assert 60.0 not in slept


# ---------------------------------------------------------------------------
# 4. Reply over cap → CrmHttpError
# ---------------------------------------------------------------------------


class TestReplyCap:
    def test_reply_over_cap_raises(self):
        # Return more than MAX_REPLY_BYTES
        big_body = b"x" * (MAX_REPLY_BYTES + 1)
        t = _make_transport([(200, {"content-type": "application/json"}, big_body)])
        client = CrmHttp(PLANTED_TOKEN, transport=t, sleep=lambda s: None, retries=0)
        with pytest.raises(CrmHttpError) as exc_info:
            client.get("/crm/v3/objects/deals")
        assert PLANTED_TOKEN not in str(exc_info.value)
        assert PLANTED_TOKEN not in repr(exc_info.value)


# ---------------------------------------------------------------------------
# 5. Planted token absent from all str / repr / stderr paths
# ---------------------------------------------------------------------------


class TestTokenNotLeaked:
    """The planted token must never appear in str(), repr() of exceptions, the client,
    CrmResponse, or in stderr output on any error path."""

    def _assert_no_token(self, obj: Any) -> None:
        assert PLANTED_TOKEN not in str(obj), f"token leaked in str(): {str(obj)!r}"
        assert PLANTED_TOKEN not in repr(obj), f"token leaked in repr(): {repr(obj)!r}"

    def test_client_repr_no_token(self):
        client = CrmHttp(PLANTED_TOKEN, sleep=lambda s: None)
        self._assert_no_token(client)

    def test_crm_response_no_token(self):
        resp = CrmResponse(status=200, headers={"x-token": PLANTED_TOKEN}, body={"id": "1"})
        self._assert_no_token(resp)

    def test_crm_http_error_no_token(self):
        exc = CrmHttpError("GET /foo failed with status 403", status=403)
        self._assert_no_token(exc)

    def test_refused_host_no_token(self):
        def transport(req, timeout, max_bytes):
            return 200, {}, b"{}"

        client = CrmHttp(PLANTED_TOKEN, transport=transport, sleep=lambda s: None)
        with pytest.raises(CrmHttpError) as exc_info:
            client._send("GET", "https://evil.example.com/api", None)
        self._assert_no_token(exc_info.value)

    def test_http_scheme_no_token(self):
        def transport(req, timeout, max_bytes):
            return 200, {}, b"{}"

        client = CrmHttp(PLANTED_TOKEN, transport=transport, sleep=lambda s: None)
        with pytest.raises(CrmHttpError) as exc_info:
            client._send("GET", "http://api.hubapi.com/crm/v3/objects/deals", None)
        self._assert_no_token(exc_info.value)

    def test_redirect_no_token(self):
        t = _make_transport([_status_empty(301, {"location": "https://api.hubapi.com/other"})])
        client = CrmHttp(PLANTED_TOKEN, transport=t, sleep=lambda s: None, retries=0)
        with pytest.raises(CrmHttpError) as exc_info:
            client.get("/crm/v3/objects/deals")
        self._assert_no_token(exc_info.value)

    def test_reply_over_cap_no_token(self):
        big_body = b"x" * (MAX_REPLY_BYTES + 1)
        t = _make_transport([(200, {}, big_body)])
        client = CrmHttp(PLANTED_TOKEN, transport=t, sleep=lambda s: None, retries=0)
        with pytest.raises(CrmHttpError) as exc_info:
            client.get("/crm/v3/objects/deals")
        self._assert_no_token(exc_info.value)

    def test_network_error_no_token(self):
        def transport(req, timeout, max_bytes):
            raise CrmHttpError("network error: OSError")

        client = CrmHttp(PLANTED_TOKEN, transport=transport, sleep=lambda s: None, retries=0)
        with pytest.raises(CrmHttpError) as exc_info:
            client.get("/crm/v3/objects/deals")
        self._assert_no_token(exc_info.value)

    def test_raise_for_no_token(self):
        resp = CrmResponse(
            status=400,
            headers={},
            body={"status": "error", "category": "VALIDATION_ERROR", "message": "bad"},
        )
        with pytest.raises(CrmHttpError) as exc_info:
            CrmHttp.raise_for(resp, "POST", "/crm/v3/objects/deals")
        self._assert_no_token(exc_info.value)

    def test_no_token_in_stderr_on_network_error(self, capsys):
        def transport(req, timeout, max_bytes):
            raise CrmHttpError("network error: OSError")

        client = CrmHttp(PLANTED_TOKEN, transport=transport, sleep=lambda s: None, retries=0)
        with contextlib.suppress(CrmHttpError):
            client.get("/crm/v3/objects/deals")
        captured = capsys.readouterr()
        assert PLANTED_TOKEN not in captured.err
        assert PLANTED_TOKEN not in captured.out


# ---------------------------------------------------------------------------
# 6. hubspot_token()
# ---------------------------------------------------------------------------


class TestHubspotToken:
    def test_returns_none_when_unset(self, tmp_path):
        # Use a temporary empty env file so the real .env doesn't interfere
        env_file = tmp_path / ".env"
        env_file.write_text("")
        with patch.dict("os.environ", {}, clear=False):
            # Ensure HUBSPOT_TOKEN not in environment
            import os

            os.environ.pop("HUBSPOT_TOKEN", None)
            result = hubspot_token(env_file=env_file)
        assert result is None

    def test_returns_value_from_env_file(self, tmp_path):
        env_file = tmp_path / ".env"
        env_file.write_text(f"HUBSPOT_TOKEN={PLANTED_TOKEN}\n")
        with patch.dict("os.environ", {}, clear=False):
            import os

            os.environ.pop("HUBSPOT_TOKEN", None)
            result = hubspot_token(env_file=env_file)
        assert result == PLANTED_TOKEN

    def test_never_raises_with_a_value(self, tmp_path):
        env_file = tmp_path / ".env"
        env_file.write_text(f"HUBSPOT_TOKEN={PLANTED_TOKEN}\n")
        # Must not raise, even with a value present
        try:
            result = hubspot_token(env_file=env_file)
            assert result is not None
        except Exception as exc:
            pytest.fail(f"hubspot_token() raised unexpectedly: {exc}")

    def test_reads_from_os_environ(self, tmp_path):
        env_file = tmp_path / ".env"
        env_file.write_text("")
        with patch.dict("os.environ", {"HUBSPOT_TOKEN": PLANTED_TOKEN}):
            result = hubspot_token(env_file=env_file)
        assert result == PLANTED_TOKEN


# ---------------------------------------------------------------------------
# 7. raise_for
# ---------------------------------------------------------------------------


class TestRaiseFor:
    def test_2xx_does_not_raise(self):
        resp = CrmResponse(status=200, headers={}, body={"id": "1"})
        CrmHttp.raise_for(resp, "GET", "/foo")  # should not raise

    def test_201_does_not_raise(self):
        resp = CrmResponse(status=201, headers={}, body={"id": "2"})
        CrmHttp.raise_for(resp, "POST", "/foo")

    def test_4xx_raises_with_category(self):
        resp = CrmResponse(
            status=400,
            headers={},
            body={"status": "error", "category": "VALIDATION_ERROR"},
        )
        with pytest.raises(CrmHttpError) as exc_info:
            CrmHttp.raise_for(resp, "POST", "/crm/v3/objects/deals")
        assert exc_info.value.status == 400
        assert exc_info.value.category == "VALIDATION_ERROR"

    def test_404_raises_no_category(self):
        resp = CrmResponse(status=404, headers={}, body=None)
        with pytest.raises(CrmHttpError) as exc_info:
            CrmHttp.raise_for(resp, "GET", "/crm/v3/objects/deals/999")
        assert exc_info.value.status == 404
        assert exc_info.value.category is None

    def test_message_contains_method_path_status(self):
        resp = CrmResponse(status=409, headers={}, body={"category": "CONFLICT"})
        with pytest.raises(CrmHttpError) as exc_info:
            CrmHttp.raise_for(resp, "POST", "/crm/v3/objects/deals")
        msg = str(exc_info.value)
        assert "POST" in msg
        assert "/crm/v3/objects/deals" in msg
        assert "409" in msg
        assert PLANTED_TOKEN not in msg


# ---------------------------------------------------------------------------
# 8. Query parameter encoding
# ---------------------------------------------------------------------------


class TestQueryParams:
    def test_params_appended_to_url(self):
        t = _make_transport([_ok_json({"data": 1})])
        client = CrmHttp(PLANTED_TOKEN, transport=t, sleep=lambda s: None)
        client.get("/crm/v3/objects/deals/123", params={"idProperty": "tc_memo_id"})
        req = t.calls[0]
        assert "idProperty=tc_memo_id" in req.full_url
