from __future__ import annotations

import httpx

from caprover_mcp.server import build_http_app, create_server

from .conftest import make_settings, run

TOKEN = "t" * 40


def http_client(tmp_path) -> httpx.AsyncClient:
    settings = make_settings(tmp_path, MCP_TRANSPORT="http", MCP_AUTH_TOKEN=TOKEN)
    app = build_http_app(create_server(settings), settings)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://mcp.test")


def test_health_is_public(tmp_path):
    async def go():
        async with http_client(tmp_path) as client:
            return await client.get("/health")

    resp = run(go())
    assert resp.status_code == 200 and resp.json()["status"] == "ok"


def test_mcp_endpoint_requires_bearer_token(tmp_path):
    async def go(headers):
        async with http_client(tmp_path) as client:
            return await client.post("/mcp", json={}, headers=headers)

    assert run(go({})).status_code == 401
    assert run(go({"Authorization": "Bearer wrong"})).status_code == 401
    assert run(go({"Authorization": "Basic " + TOKEN})).status_code == 401


def test_each_user_has_own_token(tmp_path):
    alice, bob = "a" * 40, "b" * 40
    settings = make_settings(
        tmp_path, MCP_TRANSPORT="http", MCP_AUTH_TOKENS=f"alice:{alice}, bob:{bob}"
    )
    assert settings.user_for_bearer(f"Bearer {alice}") == "alice"
    assert settings.user_for_bearer(f"bearer {bob}") == "bob"
    assert settings.user_for_bearer("Bearer " + "c" * 40) is None
    assert settings.user_for_bearer(None) is None


def test_token_list_is_validated(tmp_path):
    import pytest

    from caprover_mcp.config import ConfigError

    for value, message in [
        ("alice", "name:token"),
        (f"alice:{'a' * 40},alice:{'b' * 40}", "Duplicate"),
        (f"alice:{'a' * 40},bob:{'a' * 40}", "same token"),
        ("alice:short", "at least 32"),
    ]:
        with pytest.raises(ConfigError, match=message):
            make_settings(tmp_path, MCP_TRANSPORT="http", MCP_AUTH_TOKENS=value)


def test_tools_are_registered(tmp_path):
    server = create_server(make_settings(tmp_path))
    names = {t.name for t in run(server.list_tools())}
    assert {
        "caprover_get_app_config",
        "caprover_get_app_logs",
        "caprover_plan_config_change",
        "caprover_apply_config_change",
    } <= names
