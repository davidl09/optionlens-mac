"""Questrade OAuth for a personal app (docs/INTEGRATION.md §8): the user pastes a refresh token generated in the
API Centre; the engine redeems it at the token endpoint for an access token + API server URL and a NEW refresh
token, which replaces the old one at once (the old one is spent).

- The rotated refresh token is persisted before the access token is used: DATA_DIR/secrets/questrade.json,
  written atomically with mode 0600 (the directory 0700; on Windows the user profile's default ACL applies).
- Tokens are never logged, echoed by the API or put in a URL (the token request sends them as a form body).
- An access token is refreshed shortly before `expires_in` runs out, and after a 401 (TokenManager.invalidate).
- Questrade refusing the refresh token (expired, already used, revoked) -> state "expired": the user must paste
  a new one. Network or server trouble -> state "error"; the token is kept and the next call retries.
- The API refusing a call for an auth / permission reason (client.py, errors.py "auth": e.g. 403 code 1016, the
  app lacks the market-data permission) -> state "needs_attention" (flag), persisted: no further calls (not even
  token refreshes) until a new token is pasted.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Literal, NoReturn
from urllib.parse import urlsplit

import httpx

from ...fileio import read_json, write_json_atomic
# Questrade's bot protection answers a login that names itself a browser (net.USER_AGENT) from a non-browser with
# a challenge page (since 2026-12-11): the app says what it is
from ...net import HONEST_USER_AGENT
from .errors import classify

log = logging.getLogger(__name__)

TOKEN_URL = "https://login.questrade.com/oauth2/token"
API_HOST_SUFFIX = ".questrade.com"
EXPIRY_MARGIN_S = 300.0         # refresh this long before the access token's expires_in runs out (room to retry)
RETRY_AFTER_S = 60.0            # after a transient refresh failure, calls fail fast this long (no login storm)
PAGE_RETRY_S = 600.0            # after the login answered with a web page (a block or sign-in page): wait this long
PAGE_DETAIL = ("Questrade's login answered with a web page instead of a token. The app retries every 10 minutes; "
               "if this lasts, generate a new refresh token in Questrade's API Centre and paste it here.")
LOGIN_ATTEMPTS = 3              # a refresh tries the login this many times before it counts as failed ...
LOGIN_BACKOFF_S = (1.0, 3.0)    # ... waiting this long between attempts (Questrade's login has brief hiccups)
REJECTED = ("Questrade refused the refresh token (it expired, was already used or was revoked). "
            "Generate a new one in Questrade's API Centre and paste it here.")

State = Literal["disconnected", "connected", "expired", "error", "needs_attention"]


class TokenError(Exception):
    """No usable access token. The message is for people and never contains a token."""


class TokenRejected(TokenError):
    """Questrade refused the refresh token: a new one must be pasted."""


class NotConnected(TokenError):
    """No refresh token stored."""


class _Retry(Exception):
    """A transient login failure that is tried again (TokenManager._refresh)."""


def _is_page(r: httpx.Response) -> bool:
    """A 200 web page (HTML) where a token (JSON) was asked for."""
    return r.is_success and "html" in r.headers.get("content-type", "").lower()


def _title(r: httpx.Response) -> str | None:
    """A web page's <title> (for the log; a sign-in or block page names itself there)."""
    m = re.search(r"<title[^>]*>(.*?)</title>", r.text[:20000], re.I | re.S)
    return " ".join(m.group(1).split())[:100] if m else None


def _shape(r: httpx.Response) -> str:
    """A token response's top-level JSON field names (never values: they are tokens), for the log."""
    try:
        body = r.json()
    except ValueError:
        return "(not JSON)"
    return ",".join(sorted(body)) if isinstance(body, dict) else f"({type(body).__name__})"


class NeedsAttention(TokenError):
    """The API refused a call for an auth / permission reason (state needs_attention): a new token must be pasted."""


@dataclass(frozen=True)
class Access:
    token: str
    api_server: str        # e.g. https://api01.iq.questrade.com (no trailing slash, no /v1)
    expires_at: float      # time.time()


def api_base(raw: str) -> str:
    """The `api_server` of a token response as a base URL without a trailing '/' or '/v1' (the docs show both
    forms). Only https hosts under questrade.com are accepted: the access token is sent there."""
    url = urlsplit(str(raw).strip())
    host = url.hostname or ""
    if url.scheme != "https" or not (host == API_HOST_SUFFIX[1:] or host.endswith(API_HOST_SUFFIX)):
        raise TokenError("Questrade's token response named an unexpected API server")
    path = url.path.rstrip("/")
    path = path[:-3] if path.endswith("/v1") else path
    return f"https://{url.netloc}{path}"


class TokenStore:
    """The refresh token and connection state in one 0600 JSON file."""

    def __init__(self, path: Path):
        self.path = path

    def load(self) -> dict:
        rec = read_json(self.path)
        return rec if isinstance(rec, dict) else {}

    def save(self, rec: dict) -> None:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_json_atomic(self.path, rec, mode=0o600)

    def clear(self) -> None:
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass


def _still_auth(reason: str | None, detail: str | None) -> bool:
    """Whether a stored needs_attention flag (its `reason`, e.g. "401 code 1022 (…)", or the `detail` of an older
    version, "… (HTTP 401 code 1022: …") is still an auth-class answer by errors.classify: a flag set by an answer
    that is now classified per request (code 1022) is dropped on load. Unknown shapes are kept."""
    text = f"{reason or ''} {detail or ''}"
    code = re.search(r"\bcode (\d+)", text)
    if code is None:
        return True
    status = re.search(r"(?:^|HTTP )(\d{3})\b", text.strip())
    return classify(int(status.group(1)) if status else None, int(code.group(1))) == "auth"


class TokenManager:
    """Access tokens from the stored refresh token (one refresh at a time: a refresh token works once)."""

    def __init__(self, store: TokenStore, http: Callable[[], httpx.AsyncClient], clock: Callable[[], float] = time.time):
        self.store, self.http, self.clock = store, http, clock
        self._access: Access | None = None
        self._lock = asyncio.Lock()
        self._retry_at = 0.0
        rec = store.load()
        self._refresh_token: str | None = rec.get("refresh_token") or None
        self.state: State = rec.get("state", "connected") if self._refresh_token else "disconnected"
        self.detail: str | None = rec.get("detail")
        self.refreshed_at: str | None = rec.get("refreshed_at")
        self.reason: str | None = rec.get("reason") if self.state == "needs_attention" else None
        if self.state == "needs_attention" and not _still_auth(self.reason, self.detail):
            log.warning("questrade: cleared the stored 'needs attention' state (%s): that answer refuses one "
                        "security, not the token", self.reason or self.detail)
            self.reason = None
            self._record("connected", None)

    def unusable(self) -> str | None:
        """Why no call can be made now (not connected, token refused, waiting after a failed refresh), else None."""
        if self._refresh_token is None:
            return "not connected"
        if self.state == "expired":
            return "the refresh token was refused: paste a new one"
        if self.state == "needs_attention":
            return self.detail or "Questrade refused access: paste a new token"
        if self._access is None and self.clock() < self._retry_at:
            return self.detail or "waiting to retry the login"
        return None

    def status(self) -> dict:
        """{state, detail, refreshed_at}: never a token."""
        return {"state": self.state, "detail": self.detail, "refreshed_at": self.refreshed_at}

    async def access(self) -> Access:
        """A valid access token, refreshing when it is missing or about to expire. Raises TokenError."""
        async with self._lock:
            a = self._access
            if a is not None and a.expires_at - EXPIRY_MARGIN_S > self.clock():
                return a
            if self._refresh_token is None:
                raise NotConnected("Questrade is not connected: paste a refresh token in Settings → Data sources")
            if self.state == "expired":
                raise TokenRejected(REJECTED)
            if self.state == "needs_attention":
                raise NeedsAttention(self.detail or "Questrade refused access: paste a new token")
            usable = a is not None and a.expires_at > self.clock()   # in its refresh margin, still accepted
            if self.clock() < self._retry_at:
                if usable:
                    return a
                raise TokenError(self.detail or "waiting to retry the Questrade login")
            try:
                return await self._refresh(self._refresh_token)
            except TokenError as e:
                if type(e) is TokenError and usable:   # a transient login failure: keep using the current token
                    return a
                raise

    def current(self) -> Access | None:
        """The access token in use, without refreshing (None after an invalidation): lets a stream opened with an
        earlier token notice that it was refreshed."""
        return self._access

    def invalidate(self, used: Access) -> None:
        """The API answered 401 for `used`: the next access() refreshes."""
        if self._access is used:
            self._access = None

    def flag(self, detail: str, reason: str | None = None) -> None:
        """The API refused a call for an auth / permission reason (`detail`: what to do; `reason`: the short form,
        e.g. "403 code 1016 (missing market-data permission)"): stop calling until a new token is pasted (persisted
        with the token, so a restart does not retry)."""
        self._access = None
        self.reason = reason
        self._record("needs_attention", detail)

    async def connect(self, refresh_token: str) -> dict:
        """Redeem a pasted refresh token (replacing any stored one; clears needs_attention). Raises TokenRejected /
        TokenError."""
        token = refresh_token.strip()
        if not token or any(ch.isspace() for ch in token):
            raise TokenRejected("That does not look like a Questrade refresh token (copy it from the API Centre).")
        async with self._lock:
            self._access = None
            await self._refresh(token, pasted=True)
            self._retry_at = 0.0
        return self.status()

    def disconnect(self) -> None:
        """Forget the stored token (Questrade's API Centre can revoke it)."""
        self._access, self._refresh_token = None, None
        self.store.clear()
        self.state, self.detail, self.refreshed_at, self.reason = "disconnected", None, None, None

    async def keepalive(self, max_age_s: float) -> bool:
        """Refresh when the last refresh is older than `max_age_s`, so an idle refresh token does not lapse.
        Returns whether it refreshed; TokenError as access()."""
        last = datetime.fromisoformat(self.refreshed_at).timestamp() if self.refreshed_at else 0.0
        if self._refresh_token is None or self.state in ("expired", "needs_attention") or self.clock() - last < max_age_s:
            return False
        async with self._lock:
            await self._refresh(self._refresh_token)
        return True

    # ------------------------------------------------------------------ internals (caller holds the lock)
    def _record(self, state: State, detail: str | None) -> None:
        self.state, self.detail = state, detail
        if state != "needs_attention":
            self.reason = None
        if self._refresh_token is None:
            return
        try:
            self.store.save({"refresh_token": self._refresh_token, "state": state, "detail": detail,
                             "refreshed_at": self.refreshed_at, "reason": self.reason})
        except OSError as e:
            self.state, self.detail = "error", f"Could not save the Questrade token: {e.strerror or type(e).__name__}"
            log.error("questrade: could not save the token file (%s)", e.strerror or type(e).__name__)

    async def _refresh(self, refresh_token: str, pasted: bool = False) -> Access:
        """Redeem `refresh_token`; a transient failure (unreachable, server error, an answer that is not a token) is
        retried LOGIN_ATTEMPTS times. A refusal is final (the token is not spent by a failed attempt: Questrade answers
        400 for a spent one, which then reads as refused)."""
        for attempt in range(LOGIN_ATTEMPTS):
            try:
                return await self._login(refresh_token, pasted, last=attempt == LOGIN_ATTEMPTS - 1)
            except _Retry:
                await asyncio.sleep(LOGIN_BACKOFF_S[min(attempt, len(LOGIN_BACKOFF_S) - 1)])
        raise AssertionError("unreachable")   # the last attempt raises or returns

    async def _login(self, refresh_token: str, pasted: bool, last: bool) -> Access:
        """One login attempt; a transient failure raises _Retry unless `last`."""
        try:
            r = await self.http().post(TOKEN_URL, data={"grant_type": "refresh_token", "refresh_token": refresh_token},
                                       headers={"Accept": "application/json", "User-Agent": HONEST_USER_AGENT},
                                       follow_redirects=False)
        except httpx.HTTPError as e:
            self._fail(TokenError(f"Questrade login is unreachable ({type(e).__name__})"), pasted, last)
        if r.status_code in (400, 401, 403):
            if pasted:
                raise TokenRejected(REJECTED)
            self._access = None
            self._record("expired", REJECTED)
            log.warning("questrade: the refresh token was refused; a new one must be pasted")
            raise TokenRejected(REJECTED)
        if r.is_redirect or _is_page(r):
            # a sign-in, consent or block page, never a token: not retried at once (repeated logins make a block
            # last), and the next try waits PAGE_RETRY_S
            where = urlsplit(r.headers.get("location", ""))
            log.warning("questrade: token request answered with a web page: HTTP %s%s, %d bytes, title %r",
                        r.status_code, f" to {where.hostname}{where.path}" if r.is_redirect else "", len(r.content),
                        _title(r))
            self._fail(TokenError(PAGE_DETAIL), pasted, last=True, wait=PAGE_RETRY_S)
        if not r.is_success:
            self._fail(TokenError(f"Questrade login answered HTTP {r.status_code}"), pasted, last)
        try:
            body = r.json()
            access = Access(str(body["access_token"]), api_base(body["api_server"]),
                            self.clock() + float(body["expires_in"]))
            new_refresh = str(body["refresh_token"])
        except (ValueError, KeyError, TypeError, TokenError) as e:
            log.warning("questrade: unexpected token response: HTTP %s, %s, %d bytes, fields %s", r.status_code,
                        r.headers.get("content-type", "no content type"), len(r.content), _shape(r))
            self._fail(e if isinstance(e, TokenError) else TokenError("Questrade's token response was not understood"),
                       pasted, last)
        # The old refresh token is spent now: persist the new one before anything else.
        self._refresh_token, self._access = new_refresh, access
        self.refreshed_at = datetime.fromtimestamp(self.clock(), timezone.utc).isoformat(timespec="seconds")
        self._record("connected", None)
        log.info("questrade: access token refreshed (valid %.0f min)", (access.expires_at - self.clock()) / 60)
        return access

    def _fail(self, err: TokenError, pasted: bool, last: bool = True, wait: float = RETRY_AFTER_S) -> NoReturn:
        """A transient refresh failure: retried (_Retry) unless `last`; then a pasted token is not stored, a stored one
        is kept. While the access token in use still works, nothing is wrong yet (state unchanged; the next call
        retries after RETRY_AFTER_S); once it has run out, state error."""
        if not last:
            log.info("questrade: token refresh attempt failed (%s); retrying", err)
            raise _Retry()
        if not pasted:
            self._retry_at = self.clock() + wait
            a = self._access
            if a is None or a.expires_at <= self.clock():
                self._record("error", str(err))
        log.warning("questrade: token refresh failed: %s", err)
        raise err
