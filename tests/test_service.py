from __future__ import annotations

import json
import stat

import pytest

from caprover_mcp.changes import ChangeRequest, ValidationError
from caprover_mcp.service import ForbiddenError

from .conftest import run
from .fake_caprover import FakeCapRover, docker_frames

SECRET = "s3cretpass"


def env_of(fake: FakeCapRover, app: str) -> dict[str, str]:
    return {e["key"]: e["value"] for e in fake.apps[app]["envVars"]}


# ---------------------------------------------------------------- reading


def test_config_masks_env_values(make_service):
    config = run(make_service().get_app_config("web"))
    assert config["envVars"]["DATABASE_URL"].startswith("<hidden")
    assert SECRET not in json.dumps(config)
    assert config["currentImage"] == "ghcr.io/org/web:abc1234"
    assert "deploytoken123" not in json.dumps(config)


def test_reveal_requires_opt_in(make_service):
    with pytest.raises(ForbiddenError):
        run(make_service().get_app_config("web", reveal_secrets=True))
    config = run(
        make_service(CAPROVER_ALLOW_SECRET_REVEAL="true").get_app_config("web", reveal_secrets=True)
    )
    assert SECRET in config["envVars"]["DATABASE_URL"]


def test_logs_are_decoded_filtered_and_redacted(make_service, fake: FakeCapRover):
    fake.logs["web"] = docker_frames(
        (1, "INFO boot\n"),
        (2, f"ERROR cannot connect postgres://user:{SECRET}@db/app\n"),
    )
    logs = run(make_service().get_app_logs("web", lines=10, contains="error"))
    assert logs["lines"] == ["ERROR cannot connect [REDACTED]"]


def test_invalid_app_name_is_rejected_before_any_request(make_service, fake: FakeCapRover):
    with pytest.raises(ValidationError):
        run(make_service().get_app_logs("../etc"))
    assert fake.login_count == 0


# --------------------------------------------------------------- planning


def test_plan_changes_nothing_and_masks_values(make_service, fake: FakeCapRover):
    plan = run(
        make_service().plan_change(
            "web",
            ChangeRequest(set_env={"API_KEY": "sk-verysecret"}, unset_env=["DATABASE_URL"]),
        )
    )
    assert plan["changes"] == [
        "env API_KEY: added (<hidden: 13 chars>)",
        "env DATABASE_URL: removed",
    ]
    assert "sk-verysecret" not in json.dumps(plan)
    assert fake.update_bodies == []


@pytest.mark.parametrize(
    "app, request_, message",
    [
        ("web", ChangeRequest(set_env={"1BAD": "x"}), "Invalid env var name"),
        (
            "web",
            ChangeRequest(set_env={"A": "x"}, unset_env=["A"]),
            "both set and unset",
        ),
        ("web", ChangeRequest(unset_env=["NOPE"]), "Cannot unset missing"),
        (
            "web",
            ChangeRequest(ports=[{"hostPort": 443, "containerPort": 8000}]),
            "used by CapRover",
        ),
        (
            "web",
            ChangeRequest(ports=[{"hostPort": 5433, "containerPort": 1}]),
            "already mapped by app db",
        ),
        ("web", ChangeRequest(instance_count=50), "CAPROVER_MAX_INSTANCES"),
        ("db", ChangeRequest(instance_count=2), "persistent data"),
        ("db", ChangeRequest(force_ssl=True), "force_ssl needs"),
        ("web", ChangeRequest(container_http_port=8000), "identical"),
        ("web", ChangeRequest(), "identical"),
    ],
)
def test_plan_validation(make_service, fake: FakeCapRover, app, request_, message):
    fake.apps["db"]["hasDefaultSubDomainSsl"] = False
    with pytest.raises(ValidationError, match=message):
        run(make_service().plan_change(app, request_))


def test_read_only_and_protected_apps(make_service):
    with pytest.raises(ForbiddenError, match="READ_ONLY"):
        run(
            make_service(CAPROVER_READ_ONLY="true").plan_change(
                "web", ChangeRequest(instance_count=2)
            )
        )
    with pytest.raises(ForbiddenError, match="PROTECTED"):
        run(
            make_service(CAPROVER_PROTECTED_APPS="db, web").plan_change(
                "web", ChangeRequest(instance_count=2)
            )
        )


# ---------------------------------------------------------------- applying


def test_apply_sends_full_definition_and_keeps_other_fields(make_service, fake: FakeCapRover):
    svc = make_service()
    before = json.loads(json.dumps(fake.apps["db"]))
    plan = run(svc.plan_change("db", ChangeRequest(set_env={"LOG_LEVEL": "debug"})))
    result = run(svc.apply_plan(plan["plan_id"]))

    assert result["applied"] and not result["rolledBack"], result
    assert result["health"]["healthy"] is True
    after = fake.apps["db"]
    assert env_of(fake, "db") == {
        "DATABASE_URL": f"postgres://user:{SECRET}@db/app",
        "LOG_LEVEL": "debug",
    }
    # Fields the fake server would reset if they were missing from the body:
    for key in (
        "volumes",
        "ports",
        "instanceCount",
        "containerHttpPort",
        "notExposeAsWebApp",
        "forceSsl",
    ):
        assert after[key] == before[key], key
    assert after["appDeployTokenConfig"] == {
        "enabled": True,
        "appDeployToken": "deploytoken123",
    }

    backup_dir = svc.settings.state_dir / "backups" / "db"
    (backup_file,) = backup_dir.glob("*.json")
    assert stat.S_IMODE(backup_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(backup_dir.stat().st_mode) == 0o700


def test_plan_can_be_applied_once(make_service):
    svc = make_service()
    plan = run(svc.plan_change("web", ChangeRequest(description="hello")))
    run(svc.apply_plan(plan["plan_id"]))
    with pytest.raises(ValidationError, match="Unknown or expired"):
        run(svc.apply_plan(plan["plan_id"]))


def test_plan_expires(make_service, clock):
    svc = make_service()
    plan = run(svc.plan_change("web", ChangeRequest(description="hello")))
    clock.now += 10_000
    with pytest.raises(ValidationError, match="Unknown or expired"):
        run(svc.apply_plan(plan["plan_id"]))


def test_apply_refuses_when_config_changed_since_plan(make_service, fake: FakeCapRover):
    svc = make_service()
    plan = run(svc.plan_change("web", ChangeRequest(set_env={"A": "1"})))
    fake.apps["web"]["envVars"].append({"key": "SOMEONE_ELSE", "value": "edit"})
    with pytest.raises(ValidationError, match="changed since the plan"):
        run(svc.apply_plan(plan["plan_id"]))
    assert fake.update_bodies == []


def test_rejected_change_that_was_partly_stored_is_rolled_back(make_service, fake: FakeCapRover):
    svc = make_service()
    original = env_of(fake, "web")
    plan = run(svc.plan_change("web", ChangeRequest(set_env={"A": "1"})))
    fake.fail_update_after_store = "Port is already allocated"
    result = run(svc.apply_plan(plan["plan_id"]))

    assert result["rolledBack"] and result["rollback"]["ok"], result
    assert "Port is already allocated" in result["message"]
    assert env_of(fake, "web") == original


def test_unhealthy_app_is_rolled_back(make_service, fake: FakeCapRover):
    svc = make_service()
    fake.healthy = lambda d: not any(e["key"] == "BREAK" for e in d["envVars"])
    fake.logs["web"] = docker_frames((2, "Traceback: KeyError BREAK\n"))
    plan = run(svc.plan_change("web", ChangeRequest(set_env={"BREAK": "yes"})))
    result = run(svc.apply_plan(plan["plan_id"]))

    assert result["applied"] and result["rolledBack"] and result["rollback"]["ok"], result
    assert "unhealthy" in result["rollbackReason"]
    assert "BREAK" not in env_of(fake, "web")
    assert result["recentLogs"] == ["Traceback: KeyError BREAK"]
    assert fake.runtime("web")["status"] == "running"


def test_no_rollback_when_app_was_already_broken(make_service, fake: FakeCapRover):
    fake.healthy = lambda d: False
    fake.add_app(fake.apps["web"])  # restart tasks: now failing
    svc = make_service()
    plan = run(svc.plan_change("web", ChangeRequest(set_env={"FIX": "1"})))
    result = run(svc.apply_plan(plan["plan_id"]))
    assert result["applied"] and not result["rolledBack"]
    assert "no automatic rollback" in result["message"]


def test_without_runtime_api_config_is_still_verified(make_service, fake: FakeCapRover):
    fake.runtime_supported = False
    svc = make_service()
    plan = run(svc.plan_change("web", ChangeRequest(instance_count=2)))
    result = run(svc.apply_plan(plan["plan_id"]))
    assert result["applied"] and result["health"]["checked"] is False
    assert fake.apps["web"]["instanceCount"] == 2


def test_scale_to_zero_is_verified_as_stopped(make_service, fake: FakeCapRover):
    svc = make_service()
    plan = run(svc.plan_change("web", ChangeRequest(instance_count=0)))
    assert any("stops the app" in w for w in plan["warnings"])
    result = run(svc.apply_plan(plan["plan_id"]))
    assert result["health"]["healthy"] is True and not result["rolledBack"]


def test_restore_backup_round_trip(make_service, fake: FakeCapRover):
    svc = make_service()
    original = env_of(fake, "web")
    plan = run(svc.plan_change("web", ChangeRequest(set_env={"A": "1"}, container_http_port=9000)))
    result = run(svc.apply_plan(plan["plan_id"]))
    assert fake.apps["web"]["containerHttpPort"] == 9000

    restore = run(svc.plan_restore("web", result["backup_id"]))
    assert "env A: removed" in restore["changes"]
    assert "containerHttpPort: 9000 -> 8000" in restore["changes"]
    restored = run(svc.apply_plan(restore["plan_id"]))
    assert restored["applied"] and not restored["rolledBack"], restored
    assert env_of(fake, "web") == original
    assert fake.apps["web"]["containerHttpPort"] == 8000
    assert len(run(svc.list_backups("web"))["backups"]) == 2
