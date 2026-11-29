from __future__ import annotations

import json

import httpx

from caprover_mcp.changes import ChangeRequest

from .conftest import make_settings, run
from .fake_caprover import FakeCapRover, app_definition


def env(**pairs: str) -> list[dict[str, str]]:
    return [{"key": k, "value": v} for k, v in pairs.items()]


def test_projects_group_apps_and_flag_problems(make_service, fake: FakeCapRover):
    fake.apps.clear()
    fake.projects = [
        {"id": "p1", "name": "shop", "description": "", "parentProjectId": ""},
        {"id": "p2", "name": "api", "description": "", "parentProjectId": "p1"},
    ]
    fake.add_app(
        app_definition(
            "shop-web",
            projectId="p1",
            envVars=env(
                API_URL="http://srv-captain--shop-api:8000",
                VITE_PUBLIC_URL="https://shop-web.cr.example.com",
            ),
        )
    )
    fake.add_app(
        app_definition(
            "shop-api",
            projectId="p2",
            envVars=env(
                DATABASE_URL="postgres://u:topsecret@srv-captain--shop-db:5432/x",
                PAYMENT_URL="https://payments.cr.example.com/api",
            ),
            hasDefaultSubDomainSsl=False,
        )
    )
    fake.add_app(
        app_definition(
            "pg",
            versions=[{"version": 3, "deployedImageName": "postgres:14.5"}],
            ports=[{"hostPort": 5432, "containerPort": 5432}],
            instanceCount=1,
        )
    )

    result = run(make_service().list_projects())
    assert "topsecret" not in json.dumps(result)

    groups = {g["path"]: g for g in result["projects"]}
    assert set(groups) == {"shop", "shop / api", "(no project)"}
    web = groups["shop"]["apps"][0]
    assert web["dependsOn"] == ["shop-api"] and web["crossProjectDependencies"] == ["shop-api"]

    messages = {
        (f["app"], f["level"], f["message"].split(";")[0])
        for p in result["projects"]
        for f in p["findings"]
    }
    assert (
        "shop-api",
        "error",
        "env DATABASE_URL points to srv-captain--shop-db, but no app 'shop-db' exists",
    ) in messages
    assert (
        "shop-api",
        "warning",
        "env PAYMENT_URL uses a public *.cr.example.com URL",
    ) in messages
    assert (
        "shop-api",
        "warning",
        "public web app without HTTPS (enable HTTPS, then Force HTTPS)",
    ) in messages
    assert not any(m[0] == "shop-web" and "VITE_PUBLIC_URL" in m[2] for m in messages)
    assert any(m[0] == "pg" and "database exposed" in m[2] for m in messages)
    assert any(m[0] == "pg" and "database port published" in m[2] for m in messages)

    only = run(make_service().list_projects("shop / api"))
    assert [g["name"] for g in only["projects"]] == ["api"]


def test_http_probe_rolls_back_when_runtime_api_is_missing(tmp_path, fake: FakeCapRover, clock):
    """CapRover < runtime API: health comes from probing the app's URL."""
    from caprover_mcp.client import CapRoverClient
    from caprover_mcp.service import CapRoverService

    fake.runtime_supported = False

    def probe(request: httpx.Request) -> httpx.Response:
        port = fake.apps["web"]["containerHttpPort"]
        return httpx.Response(200 if port == 8000 else 502)

    settings = make_settings(tmp_path, CAPROVER_HEALTH_PROBE="public")
    svc = CapRoverService(
        settings,
        CapRoverClient(settings, transport=fake.transport()),
        sleep=clock.sleep,
        clock=clock,
        probe_transport=httpx.MockTransport(probe),
    )
    ok = run(
        svc.apply_plan(run(svc.plan_change("web", ChangeRequest(set_env={"A": "1"})))["plan_id"])
    )
    assert ok["health"]["healthy"] is True and not ok["rolledBack"], ok
    assert ok["health"]["detail"] == "GET https://web.cr.example.com/ -> HTTP 200"

    bad = run(
        svc.apply_plan(
            run(svc.plan_change("web", ChangeRequest(container_http_port=81)))["plan_id"]
        )
    )
    assert bad["rolledBack"] and bad["rollback"]["ok"], bad
    assert "HTTP 502" in bad["rollbackReason"]
    assert fake.apps["web"]["containerHttpPort"] == 8000


def test_internal_probe_url(tmp_path):
    settings = make_settings(
        tmp_path,
        CAPROVER_URL="http://captain-captain:3000",
        CAPROVER_HEALTH_PROBE="auto",
    )
    assert settings.health_probe == "internal"


def test_runtime_ok_but_wrong_http_port_is_rolled_back(tmp_path, fake: FakeCapRover, clock):
    """New CapRover: tasks run fine, but nginx gets 502 because the HTTP port is wrong."""
    from caprover_mcp.client import CapRoverClient
    from caprover_mcp.service import CapRoverService

    def probe(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200 if fake.apps["web"]["containerHttpPort"] == 8000 else 502)

    settings = make_settings(tmp_path, CAPROVER_HEALTH_PROBE="public")
    svc = CapRoverService(
        settings,
        CapRoverClient(settings, transport=fake.transport()),
        sleep=clock.sleep,
        clock=clock,
        probe_transport=httpx.MockTransport(probe),
    )
    plan = run(svc.plan_change("web", ChangeRequest(container_http_port=81)))
    result = run(svc.apply_plan(plan["plan_id"]))
    assert result["rolledBack"] and result["rollback"]["ok"], result
    assert "HTTP 502" in result["rollbackReason"]

    ok = run(
        svc.apply_plan(run(svc.plan_change("web", ChangeRequest(set_env={"A": "1"})))["plan_id"])
    )
    assert ok["health"]["healthy"] and "HTTP 200" in ok["health"]["detail"], ok
