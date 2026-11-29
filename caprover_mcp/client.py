"""HTTP client for the CapRover API (v2).

Authentication: logs in with CAPROVER_PASSWORD (plus a TOTP code when CAPROVER_OTP_SECRET is set),
keeps the returned token in memory and in a 0600 cache file, and logs in again once when CapRover
reports the token as invalid or expired. Passwords and tokens are never logged or returned.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import struct
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from .config import Settings

logger = logging.getLogger(__name__)

API_PREFIX = "/api/v2"

# CapRover ApiStatusCodes
STATUS_OK = 100
STATUS_OK_DEPLOY_STARTED = 101
STATUS_OK_PARTIALLY = 102
STATUS_ERROR_NOT_AUTHORIZED = 1102
STATUS_WRONG_PASSWORD = 1105
STATUS_AUTH_TOKEN_INVALID = 1106
STATUS_NOT_FOUND = 1111
STATUS_PASSWORD_BACK_OFF = 1113
STATUS_ERROR_OTP_REQUIRED = 1114

OK_STATUSES = {STATUS_OK, STATUS_OK_DEPLOY_STARTED, STATUS_OK_PARTIALLY}
RELOGIN_STATUSES = {STATUS_ERROR_NOT_AUTHORIZED, STATUS_AUTH_TOKEN_INVALID}

# Log in again this long before the token's own expiry (tokens last 480h on current CapRover).
TOKEN_REFRESH_MARGIN = 3600
LOGIN_FAILURE_COOLDOWN = 60.0


class CapRoverError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class AuthError(CapRoverError):
    pass


class NotFoundError(CapRoverError):
    pass


class NotSupportedError(CapRoverError):
    """The endpoint does not exist on this CapRover version."""


def totp(secret_b32: str, now: float | None = None, step: int = 30, digits: int = 6) -> str:
    """RFC 6238 TOTP code, as produced by authenticator apps for CapRover 2FA."""
    secret = secret_b32.upper().replace(" ", "")
    secret += "=" * (-len(secret) % 8)
    key = base64.b32decode(secret)
    counter = int((time.time() if now is None else now) // step)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(code % 10**digits).zfill(digits)


def token_expiry(token: str) -> float | None:
    """Read `exp` from a JWT payload without verifying it; None if the token is not a JWT."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        exp = json.loads(base64.urlsafe_b64decode(payload)).get("exp")
        return float(exp) if exp is not None else None
    except IndexError, ValueError, AttributeError, TypeError:
        return None


class TokenCache:
    """Stores the CapRover token on disk (mode 0600), keyed by server URL."""

    def __init__(self, path: Path, server_url: str):
        self.path = path
        self.server_url = server_url

    def load(self) -> str | None:
        try:
            data = json.loads(self.path.read_text())
        except OSError, ValueError:
            return None
        if data.get("server") != self.server_url or not isinstance(data.get("token"), str):
            return None
        return data["token"]

    def save(self, token: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump({"server": self.server_url, "token": token, "saved_at": time.time()}, fh)
        os.replace(tmp, self.path)

    def clear(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


class CapRoverClient:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        headers = {
            "accept": "application/json",
            "content-type": "application/json;charset=UTF-8",
            "x-namespace": settings.namespace,
        }
        if settings.caprover_url.startswith("http://"):
            # Plain HTTP means the internal port (captain-captain:3000 or an SSH tunnel). With
            # "Force HTTPS" on, captain redirects to :443 unless the request says it came through
            # TLS, which is what nginx tells it for dashboard traffic.
            headers["x-forwarded-proto"] = "https"
        self._http = httpx.AsyncClient(
            base_url=settings.caprover_url,
            timeout=settings.request_timeout,
            verify=settings.verify_tls,
            transport=transport,
            headers=headers,
        )
        self._cache = (
            TokenCache(settings.state_dir / "token.json", settings.caprover_url)
            if settings.token_cache and settings.can_login
            else None
        )
        self._token: str | None = None
        self._token_source = "none"
        self._static_rejected = False
        self._login_blocked_until = 0.0
        self._login_block_reason = ""
        self._login_lock = asyncio.Lock()

    async def aclose(self) -> None:
        await self._http.aclose()

    # ------------------------------------------------------------------ auth

    def auth_status(self) -> dict[str, Any]:
        exp = token_expiry(self._token) if self._token else None
        return {
            "server": self.settings.caprover_url,
            "has_token": self._token is not None,
            "token_source": self._token_source,
            "token_expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(exp))
            if exp
            else None,
            "can_relogin": self.settings.can_login,
            "uses_otp": bool(self.settings.otp_secret),
            "token_cache_file": str(self._cache.path) if self._cache else None,
        }

    async def _get_token(self) -> str:
        if self._token and not self._expiring(self._token):
            return self._token
        async with self._login_lock:
            if self._token and not self._expiring(self._token):
                return self._token
            if not self._token:
                if self.settings.static_token and not self._static_rejected:
                    self._token, self._token_source = self.settings.static_token, "env"
                    return self._token
                if self._cache:
                    cached = self._cache.load()
                    if cached and not self._expiring(cached):
                        self._token, self._token_source = cached, "cache"
                        return cached
            return await self._login()

    def _expiring(self, token: str) -> bool:
        exp = token_expiry(token)
        return exp is not None and exp - time.time() < TOKEN_REFRESH_MARGIN

    async def _login(self) -> str:
        """Must be called with _login_lock held."""
        if not self.settings.password:
            raise AuthError(
                "CapRover token is invalid or expired and CAPROVER_PASSWORD is not set, "
                "so the MCP cannot log in again. Set CAPROVER_PASSWORD or a new CAPROVER_AUTH_TOKEN."
            )
        if self._login_blocked_until > time.monotonic():
            # CapRover locks logins for 30s after 5 failures; do not let tool retries trigger it.
            raise AuthError(f"{self._login_block_reason} (not retrying for a minute)")
        try:
            return await self._do_login()
        except AuthError as exc:
            if exc.status in (STATUS_WRONG_PASSWORD, STATUS_PASSWORD_BACK_OFF):
                self._login_blocked_until = time.monotonic() + LOGIN_FAILURE_COOLDOWN
                self._login_block_reason = str(exc)
            raise

    async def _do_login(self) -> str:
        assert self.settings.password
        body: dict[str, str] = {"password": self.settings.password}
        if self.settings.otp_secret:
            body["otpToken"] = totp(self.settings.otp_secret)
        try:
            resp = await self._http.post(f"{API_PREFIX}/login", json=body)
        except httpx.HTTPError as exc:
            raise CapRoverError(f"Cannot reach CapRover for login: {type(exc).__name__}") from exc
        payload = _json(resp)
        status = payload.get("status")
        if status in OK_STATUSES:
            token = (payload.get("data") or {}).get("token")
            if not token:
                raise AuthError("CapRover login succeeded but returned no token")
            self._token, self._token_source = token, "login"
            if self._cache:
                try:
                    self._cache.save(token)
                except OSError as exc:
                    logger.warning("Could not write token cache: %s", exc)
            logger.info("Logged in to CapRover at %s", self.settings.caprover_url)
            return token
        if status == STATUS_WRONG_PASSWORD:
            raise AuthError("CapRover rejected CAPROVER_PASSWORD (wrong password)", status)
        if status == STATUS_ERROR_OTP_REQUIRED:
            raise AuthError(
                "CapRover has 2FA enabled: set CAPROVER_OTP_SECRET to the TOTP secret",
                status,
            )
        if status == STATUS_PASSWORD_BACK_OFF:
            raise AuthError("CapRover is rate-limiting logins; wait 30 seconds", status)
        raise AuthError(f"CapRover login failed: {payload.get('description')}", status)

    async def _invalidate(self, token: str) -> None:
        async with self._login_lock:
            if self._token == token:
                if self._token_source == "env":
                    self._static_rejected = True
                self._token, self._token_source = None, "none"
                if self._cache:
                    self._cache.clear()

    # ------------------------------------------------------------- requests

    async def request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        params: dict[str, str] | None = None,
    ) -> Any:
        """Call an authenticated endpoint and return its `data`, logging in again once if needed."""
        for attempt in (1, 2):
            token = await self._get_token()
            try:
                resp = await self._http.request(
                    method,
                    API_PREFIX + path,
                    json=json_body,
                    params=params,
                    headers={"x-captain-auth": token},
                )
            except httpx.HTTPError as exc:
                raise CapRoverError(f"Request to CapRover failed: {type(exc).__name__}") from exc

            if resp.status_code == 404:
                raise NotSupportedError(f"{method} {path} is not available on this CapRover")
            payload = _json(resp)
            status = payload.get("status")

            if status in RELOGIN_STATUSES and attempt == 1:
                await self._invalidate(token)
                if self.settings.can_login:
                    continue
            if status in OK_STATUSES:
                return payload.get("data")
            message = payload.get("description") or f"CapRover error status {status}"
            if status in RELOGIN_STATUSES:
                raise AuthError(message, status)
            if status == STATUS_NOT_FOUND:
                raise NotFoundError(message, status)
            raise CapRoverError(message, status)
        raise AuthError("CapRover rejected the token after logging in again")

    # ------------------------------------------------------------ endpoints

    async def list_app_definitions(self) -> dict[str, Any]:
        return await self.request("GET", "/user/apps/appDefinitions")

    async def list_projects(self) -> list[dict[str, Any]]:
        """Projects (CapRover >= 1.13); [] on older servers."""
        try:
            data = await self.request("GET", "/user/projects")
        except NotSupportedError:
            return []
        return (data or {}).get("projects") or []

    async def get_app_definition(self, app_name: str) -> dict[str, Any]:
        data = await self.list_app_definitions()
        for app in data.get("appDefinitions", []):
            if app.get("appName") == app_name:
                return app
        raise NotFoundError(f"App '{app_name}' does not exist")

    async def update_app_definition(self, definition: dict[str, Any]) -> None:
        """Full update. CapRover resets every field that is missing, so send the whole definition."""
        await self.request("POST", "/user/apps/appDefinitions/update", json_body=definition)

    async def get_runtime_logs_hex(self, app_name: str) -> str:
        data = await self.request(
            "GET",
            f"/user/apps/appData/{quote(app_name)}/logs",
            params={"encoding": "hex"},
        )
        return (data or {}).get("logs") or ""

    async def get_build_status(self, app_name: str) -> dict[str, Any]:
        return await self.request("GET", f"/user/apps/appData/{quote(app_name)}")

    async def get_app_runtime(self, app_name: str) -> dict[str, Any]:
        """Swarm task status. Only on recent CapRover; raises NotSupportedError otherwise."""
        return await self.request("GET", f"/user/apps/runtime/{quote(app_name)}")


def _json(resp: httpx.Response) -> dict[str, Any]:
    try:
        payload = resp.json()
    except ValueError as exc:
        raise CapRoverError(
            f"CapRover returned a non-JSON response (HTTP {resp.status_code}); "
            "check CAPROVER_URL points at the dashboard/API"
        ) from exc
    if not isinstance(payload, dict):
        raise CapRoverError("CapRover returned an unexpected response")
    return payload
