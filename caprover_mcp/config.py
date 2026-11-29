"""Settings read from environment variables. Invalid or missing values fail at startup."""

from __future__ import annotations

import hmac
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

TRUE_VALUES = {"1", "true", "yes", "on"}
FALSE_VALUES = {"0", "false", "no", "off", ""}
MIN_MCP_AUTH_TOKEN_LENGTH = 32


class ConfigError(ValueError):
    """Raised when the environment does not describe a usable configuration."""


@dataclass(frozen=True)
class Settings:
    # CapRover connection
    caprover_url: str
    password: str | None
    otp_secret: str | None
    static_token: str | None
    namespace: str
    verify_tls: bool
    request_timeout: float

    # Local state: token cache and config backups
    state_dir: Path
    token_cache: bool
    backup_keep: int

    # Write safety
    read_only: bool
    protected_apps: frozenset[str]
    allow_secret_reveal: bool
    max_instances: int
    verify_timeout: float
    plan_ttl: float
    health_probe: str  # internal | public | off

    # MCP transport
    transport: str
    host: str
    port: int
    mcp_tokens: tuple[tuple[str, str], ...]  # (user name, bearer token)
    allowed_hosts: tuple[str, ...]

    @property
    def can_login(self) -> bool:
        return bool(self.password)

    def user_for_bearer(self, authorization: str | None) -> str | None:
        """Name of the user whose token is in an `Authorization: Bearer ...` header."""
        if not authorization:
            return None
        scheme, _, value = authorization.partition(" ")
        if scheme.lower() != "bearer":
            return None
        presented = value.strip().encode()
        match = None
        for (
            name,
            token,
        ) in self.mcp_tokens:  # compare against every token: no early exit
            if hmac.compare_digest(presented, token.encode()):
                match = name
        return match

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        env = os.environ if env is None else env

        url = env.get("CAPROVER_URL", "").strip().rstrip("/")
        if not url:
            raise ConfigError("CAPROVER_URL is required, e.g. https://captain.example.com")
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        url = url.split("/#")[0]

        password = env.get("CAPROVER_PASSWORD") or None
        static_token = env.get("CAPROVER_AUTH_TOKEN") or None
        if not password and not static_token:
            raise ConfigError("Set CAPROVER_PASSWORD (recommended) or CAPROVER_AUTH_TOKEN")

        transport = env.get("MCP_TRANSPORT", "stdio").strip().lower()
        if transport not in {"stdio", "http"}:
            raise ConfigError("MCP_TRANSPORT must be 'stdio' or 'http'")

        mcp_tokens = _parse_tokens(env)
        if transport == "http" and not mcp_tokens:
            raise ConfigError(
                "MCP_AUTH_TOKEN (or MCP_AUTH_TOKENS=name:token,...) is required when MCP_TRANSPORT=http"
            )

        health_probe = env.get("CAPROVER_HEALTH_PROBE", "auto").strip().lower()
        if health_probe not in {"auto", "internal", "public", "off"}:
            raise ConfigError("CAPROVER_HEALTH_PROBE must be auto, internal, public or off")
        if health_probe == "auto":
            # Inside the CapRover cluster apps are reachable as srv-captain--<app>:<port>.
            inside = url.split("://", 1)[1].split(":")[0].split("/")[0] == "captain-captain"
            health_probe = "internal" if inside else "public"

        state_dir = Path(
            env.get("CAPROVER_MCP_STATE_DIR") or Path.home() / ".local/state/caprover-mcp"
        ).expanduser()

        return cls(
            caprover_url=url,
            password=password,
            otp_secret=(env.get("CAPROVER_OTP_SECRET") or "").replace(" ", "") or None,
            static_token=static_token,
            namespace=env.get("CAPROVER_NAMESPACE", "captain"),
            verify_tls=_bool(env, "CAPROVER_VERIFY_TLS", True),
            request_timeout=_float(env, "CAPROVER_REQUEST_TIMEOUT", 60.0, minimum=1),
            state_dir=state_dir,
            token_cache=_bool(env, "CAPROVER_TOKEN_CACHE", True),
            backup_keep=_int(env, "CAPROVER_BACKUP_KEEP", 50, minimum=1),
            read_only=_bool(env, "CAPROVER_READ_ONLY", False),
            protected_apps=frozenset(_csv(env.get("CAPROVER_PROTECTED_APPS", ""))),
            allow_secret_reveal=_bool(env, "CAPROVER_ALLOW_SECRET_REVEAL", False),
            max_instances=_int(env, "CAPROVER_MAX_INSTANCES", 10, minimum=1),
            verify_timeout=_float(env, "CAPROVER_VERIFY_TIMEOUT", 120.0, minimum=0),
            plan_ttl=_float(env, "CAPROVER_PLAN_TTL", 900.0, minimum=30),
            health_probe=health_probe,
            transport=transport,
            host=env.get("MCP_HOST", "0.0.0.0" if transport == "http" else "127.0.0.1"),
            port=_int(env, "PORT", 8000, minimum=1),
            mcp_tokens=mcp_tokens,
            allowed_hosts=tuple(_csv(env.get("MCP_ALLOWED_HOSTS", ""))),
        )


def _parse_tokens(env: Mapping[str, str]) -> tuple[tuple[str, str], ...]:
    """MCP_AUTH_TOKEN=<token> (user "default") and/or MCP_AUTH_TOKENS=name:token,name2:token2."""
    pairs: list[tuple[str, str]] = []
    if env.get("MCP_AUTH_TOKEN"):
        pairs.append(("default", env["MCP_AUTH_TOKEN"].strip()))
    for item in _csv(env.get("MCP_AUTH_TOKENS", "")):
        name, sep, token = item.partition(":")
        if not sep or not name.strip() or not token.strip():
            raise ConfigError("MCP_AUTH_TOKENS must look like name:token,name2:token2")
        pairs.append((name.strip(), token.strip()))
    names = [n for n, _ in pairs]
    if len(set(names)) != len(names):
        raise ConfigError("Duplicate user name in MCP_AUTH_TOKEN(S)")
    if len({t for _, t in pairs}) != len(pairs):
        raise ConfigError("Two MCP users share the same token")
    for name, token in pairs:
        if len(token) < MIN_MCP_AUTH_TOKEN_LENGTH:
            raise ConfigError(
                f"MCP token of '{name}' must be at least {MIN_MCP_AUTH_TOKEN_LENGTH} characters "
                "(generate one with: openssl rand -hex 32)"
            )
    return tuple(pairs)


def _csv(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def _bool(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = env.get(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in TRUE_VALUES:
        return True
    if value in FALSE_VALUES:
        return False
    raise ConfigError(f"{name} must be true or false, got {raw!r}")


def _int(env: Mapping[str, str], name: str, default: int, minimum: int) -> int:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc
    if value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}")
    return value


def _float(env: Mapping[str, str], name: str, default: float, minimum: float) -> float:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc
    if value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}")
    return value
