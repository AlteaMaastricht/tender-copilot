"""HTTP client for the HubSpot CRM API (C0).

POST, GET and PATCH JSON to a single allowlisted host over HTTPS.
No redirects, 30 s timeout, 1 MB reply cap, 2 KB error-body cap.
GET retries on 429 / 5xx / network errors (at most `retries` times).
POST and PATCH are never retried here — the caller decides (CR1 / CR7).

The Bearer token is never placed in repr, str, exception messages or logs.
"""

from __future__ import annotations

import contextlib
import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

from llm.env import read_key

HUBSPOT_TOKEN_ENV = "HUBSPOT_TOKEN"
ALLOWED_HOSTS = frozenset({"api.hubapi.com"})
TIMEOUT_SECONDS = 30
MAX_REPLY_BYTES = 1024 * 1024  # 1 MB
MAX_ERROR_BODY_BYTES = 2048  # 2 KB

_BASE_URL = "https://api.hubapi.com"

# Transport signature mirrors ingest/http.py: (request, timeout, max_bytes) → reply tuple
Transport = Callable[[urllib.request.Request, float, int], tuple[int, Mapping[str, str], bytes]]


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class CrmHttpError(Exception):
    """A refused request, a reply over the size cap, or any HTTP / network error.

    Carries `.status` (int | None) and `.category` (str | None).
    The message contains only the method, path and status — never the token,
    headers, query strings or response bodies.
    """

    def __init__(
        self,
        message: str,
        status: int | None = None,
        category: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.category = category

    def __repr__(self) -> str:
        return f"CrmHttpError({self.args[0]!r}, status={self.status!r}, category={self.category!r})"


# ---------------------------------------------------------------------------
# Response
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CrmResponse:
    """Parsed reply from the HubSpot API.

    `body` is the JSON-decoded object, or None when the reply had no body.
    Non-2xx replies are returned as CrmResponse; the caller can turn them into
    CrmHttpError with raise_for().
    """

    status: int
    headers: Mapping[str, str]
    body: Any  # parsed JSON or None

    def __repr__(self) -> str:
        # Keep repr safe: never include headers (might carry Set-Cookie etc.)
        return f"CrmResponse(status={self.status!r}, body={self.body!r})"

    def __str__(self) -> str:
        return repr(self)


# ---------------------------------------------------------------------------
# Token helper
# ---------------------------------------------------------------------------


def hubspot_token(env_file: Path | None = None) -> str | None:
    """Return the HubSpot token from the environment or .env, or None when unset."""
    return read_key(HUBSPOT_TOKEN_ENV, env_file)


# ---------------------------------------------------------------------------
# Real urllib transport
# ---------------------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:  # type: ignore[override]
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _urllib_transport(
    req: urllib.request.Request, timeout: float, max_bytes: int
) -> tuple[int, Mapping[str, str], bytes]:
    """Real network transport.  Reads at most max_bytes + 1 so the caller detects overruns."""
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            headers: Mapping[str, str] = {k.lower(): v for k, v in resp.headers.items()}
            body = resp.read(max_bytes + 1)
            return resp.status, headers, body
    except urllib.error.HTTPError as exc:
        headers = {k.lower(): v for k, v in exc.headers.items()}
        status = exc.code
        body = b""
        with contextlib.suppress(Exception):
            body = (exc.read(MAX_ERROR_BODY_BYTES + 1)) or b""
        exc.close()
        return status, headers, body
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise CrmHttpError(f"network error: {type(exc).__name__}") from None


# ---------------------------------------------------------------------------
# CrmHttp
# ---------------------------------------------------------------------------


class CrmHttp:
    """Thin JSON client for the HubSpot REST API.

    Parameters
    ----------
    token:
        Bearer token (private app token).  Never printed or exposed.
    transport:
        Injected for tests.  Defaults to the real urllib transport.
    sleep:
        Injected for tests.  Defaults to time.sleep.
    retries:
        Maximum number of *extra* attempts for GET after a retriable error.
        Default 2 means up to 3 total attempts.
    """

    def __init__(
        self,
        token: str,
        *,
        transport: Transport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        retries: int = 2,
    ) -> None:
        self.__token = token  # name-mangled; not in default repr
        self._transport = transport or _urllib_transport
        self._sleep = sleep
        self._retries = retries

    # ------------------------------------------------------------------
    # repr / str — token must never appear
    # ------------------------------------------------------------------

    def __repr__(self) -> str:
        return f"CrmHttp(retries={self._retries!r})"

    def __str__(self) -> str:
        return repr(self)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def get(self, path: str, params: Mapping[str, str] | None = None) -> CrmResponse:
        """GET `path` with optional query string.  Retried on 429, 5xx and network errors.

        3xx redirects and over-cap errors are raised immediately — they are never retried.
        Only transport-level failures (network errors, i.e. CrmHttpError with status=None)
        and HTTP 429 / 5xx responses trigger a retry.
        """
        url = self._build_url(path, params)
        last_exc: CrmHttpError | None = None
        for attempt in range(self._retries + 1):
            try:
                resp = self._send("GET", url, body_bytes=None)
            except CrmHttpError as exc:
                # Re-raise immediately for HTTP-status errors (3xx, size-cap).
                # Only network errors (status is None) are eligible for retry.
                if exc.status is not None:
                    raise
                last_exc = exc
                if attempt < self._retries:
                    self._sleep(1.0)
                continue
            if resp.status == 429:
                retry_after = _parse_retry_after(resp.headers)
                if attempt < self._retries:
                    self._sleep(retry_after)
                    continue
                return resp
            if 500 <= resp.status < 600 and attempt < self._retries:
                self._sleep(1.0)
                continue
            return resp
        if last_exc is not None:
            raise last_exc
        # Unreachable in practice, but keeps the type checker happy.
        raise CrmHttpError(f"GET {path}: all retries exhausted")  # pragma: no cover

    def post(self, path: str, body: Mapping[str, Any]) -> CrmResponse:
        """POST JSON to `path`.  Never retried here — the caller decides (CR1)."""
        url = self._build_url(path)
        return self._send("POST", url, body_bytes=_encode(body))

    def patch(self, path: str, body: Mapping[str, Any]) -> CrmResponse:
        """PATCH JSON to `path`.  Never retried here."""
        url = self._build_url(path)
        return self._send("PATCH", url, body_bytes=_encode(body))

    # ------------------------------------------------------------------
    # raise_for — the caller decides which responses are errors
    # ------------------------------------------------------------------

    @staticmethod
    def raise_for(resp: CrmResponse, method: str, path: str) -> None:
        """Raise CrmHttpError when resp.status is not 2xx.

        The message contains method, path and status only — never the token,
        headers or body.
        """
        if 200 <= resp.status < 300:
            return
        category: str | None = None
        if isinstance(resp.body, dict):
            category = resp.body.get("category") or None
        raise CrmHttpError(
            f"{method} {path} failed with status {resp.status}",
            status=resp.status,
            category=category,
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _build_url(path: str, params: Mapping[str, str] | None = None) -> str:
        if not path.startswith("/"):
            raise CrmHttpError(f"path must start with '/': {path!r}")
        parts = urlsplit(_BASE_URL + path)
        if parts.hostname not in ALLOWED_HOSTS:
            raise CrmHttpError(f"host {parts.hostname!r} is not in the allowlist")
        if parts.scheme != "https":
            raise CrmHttpError(f"only HTTPS is allowed, got {parts.scheme!r}")
        url = _BASE_URL + path
        if params:
            url = url + ("&" if "?" in url else "?") + urlencode(params)
        return url

    def _send(self, method: str, url: str, body_bytes: bytes | None) -> CrmResponse:
        """Build the urllib Request and invoke the transport."""
        parts = urlsplit(url)
        # Guard: refuse non-HTTPS and non-allowlisted hosts (belt-and-suspenders).
        if parts.scheme != "https":
            raise CrmHttpError(f"only HTTPS is allowed, got scheme {parts.scheme!r}")
        if parts.hostname not in ALLOWED_HOSTS:
            raise CrmHttpError(
                f"host {parts.hostname!r} not in allowlist; refusing {method} {parts.path}"
            )

        headers: dict[str, str] = {
            "Authorization": f"Bearer {self.__token}",
            "Content-Type": "application/json",
        }
        req = urllib.request.Request(
            url,
            data=body_bytes,
            headers=headers,
            method=method,
        )

        path = parts.path or "/"
        status, resp_headers, raw = self._transport(req, TIMEOUT_SECONDS, MAX_REPLY_BYTES)

        # 3xx — no redirects are followed; refuse them.
        if 300 <= status < 400:
            raise CrmHttpError(
                f"{method} {path} returned redirect {status}; redirects are not followed",
                status=status,
            )

        # Size cap
        if len(raw) > MAX_REPLY_BYTES:
            raise CrmHttpError(
                f"{method} {path} reply exceeds {MAX_REPLY_BYTES} bytes",
                status=status,
            )

        # Cap error body
        if status >= 400 and len(raw) > MAX_ERROR_BODY_BYTES:
            raw = raw[:MAX_ERROR_BODY_BYTES]

        body: Any = None
        if raw:
            try:
                body = json.loads(raw)
            except ValueError:
                body = None

        return CrmResponse(status=status, headers=resp_headers, body=body)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _encode(obj: Mapping[str, Any]) -> bytes:
    return json.dumps(obj, separators=(",", ":")).encode()


def _parse_retry_after(headers: Mapping[str, str]) -> float:
    """Return the Retry-After value in seconds (up to 10 s), defaulting to 1 s."""
    raw = headers.get("retry-after") or headers.get("Retry-After")
    if raw is None:
        return 1.0
    try:
        value = float(raw)
        return min(max(value, 0.0), 10.0)
    except ValueError:
        return 1.0
