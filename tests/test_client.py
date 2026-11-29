from __future__ import annotations

import stat

import pytest

from caprover_mcp.client import AuthError, CapRoverClient, NotSupportedError, totp
from caprover_mcp.config import ConfigError, Settings

from .conftest import make_settings, run
from .fake_caprover import FakeCapRover


def test_totp_matches_rfc6238_vector():
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # "12345678901234567890"
    assert totp(secret, now=59, digits=8) == "94287082"
    assert totp(secret, now=1111111109, digits=8) == "07081804"


def test_login_caches_token_in_private_file(tmp_path, fake: FakeCapRover):
    settings = make_settings(tmp_path)
    run(CapRoverClient(settings, transport=fake.transport()).list_app_definitions())
    assert fake.login_count == 1

    cache = settings.state_dir / "token.json"
    assert stat.S_IMODE(cache.stat().st_mode) == 0o600
    assert "pw" not in cache.read_text()

    # A new process reuses the cached token instead of logging in again
    client = CapRoverClient(settings, transport=fake.transport())
    run(client.list_app_definitions())
    assert fake.login_count == 1
    assert client.auth_status()["token_source"] == "cache"


def test_relogs_in_once_when_token_expires(tmp_path, fake: FakeCapRover):
    client = CapRoverClient(make_settings(tmp_path), transport=fake.transport())
    run(client.list_app_definitions())
    fake.valid_tokens.clear()  # server restarted / password changed / token expired

    data = run(client.list_app_definitions())
    assert len(data["appDefinitions"]) == 2
    assert fake.login_count == 2


def test_wrong_password_fails_without_retry_loop(tmp_path):
    fake = FakeCapRover(password="other")
    client = CapRoverClient(make_settings(tmp_path), transport=fake.transport())
    with pytest.raises(AuthError, match="wrong password"):
        run(client.list_app_definitions())
    # Further tool calls must not hammer the login (CapRover locks after 5 failures)
    with pytest.raises(AuthError, match="not retrying"):
        run(client.list_app_definitions())
    assert fake.login_count == 1


def test_otp_secret_is_used_for_2fa(tmp_path):
    secret = "JBSWY3DPEHPK3PXP"
    fake = FakeCapRover(otp_secret=secret)
    with pytest.raises(AuthError, match="CAPROVER_OTP_SECRET"):
        run(
            CapRoverClient(
                make_settings(tmp_path), transport=fake.transport()
            ).list_app_definitions()
        )

    client = CapRoverClient(
        make_settings(tmp_path, CAPROVER_OTP_SECRET=secret), transport=fake.transport()
    )
    run(client.list_app_definitions())


def test_static_token_without_password(tmp_path, fake: FakeCapRover):
    run(CapRoverClient(make_settings(tmp_path), transport=fake.transport())._get_token())
    token = next(iter(fake.valid_tokens))
    settings = make_settings(tmp_path, CAPROVER_PASSWORD="", CAPROVER_AUTH_TOKEN=token)
    client = CapRoverClient(settings, transport=fake.transport())
    run(client.list_app_definitions())
    assert client.auth_status()["token_source"] == "env"

    fake.valid_tokens.clear()
    with pytest.raises(AuthError):
        run(client.list_app_definitions())


def test_missing_endpoint_is_reported_as_not_supported(tmp_path, fake: FakeCapRover):
    fake.runtime_supported = False
    client = CapRoverClient(make_settings(tmp_path), transport=fake.transport())
    with pytest.raises(NotSupportedError):
        run(client.get_app_runtime("web"))


@pytest.mark.parametrize(
    "env, message",
    [
        ({}, "CAPROVER_URL"),
        ({"CAPROVER_URL": "https://c"}, "CAPROVER_PASSWORD"),
        (
            {
                "CAPROVER_URL": "https://c",
                "CAPROVER_PASSWORD": "x",
                "MCP_TRANSPORT": "http",
            },
            "MCP_AUTH_TOKEN",
        ),
        (
            {
                "CAPROVER_URL": "https://c",
                "CAPROVER_PASSWORD": "x",
                "MCP_TRANSPORT": "http",
                "MCP_AUTH_TOKEN": "short",
            },
            "at least 32",
        ),
        (
            {
                "CAPROVER_URL": "https://c",
                "CAPROVER_PASSWORD": "x",
                "CAPROVER_READ_ONLY": "maybe",
            },
            "true or false",
        ),
    ],
)
def test_settings_fail_fast(env, message):
    with pytest.raises(ConfigError, match=message):
        Settings.from_env(env)
