"""Operations exposed as MCP tools. Writes follow plan -> apply -> verify -> (rollback).

apply_plan:
  1. Re-read the app; abort if its config changed since the plan (fingerprint) or it is building.
  2. Save a backup of the current definition.
  3. Send the full desired definition (never a partial one: CapRover resets missing fields).
  4. Re-read and compare every stored field with what was sent.
  5. When containers restart, wait until the new tasks run and stay up.
  6. If any of 3-5 fails, send the backup back and verify that too.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from .analysis import analyze_projects
from .backups import BackupStore
from .changes import (
    ChangeRequest,
    ValidationError,
    build_plan,
    comparable_view,
    env_pairs,
    fingerprint,
    mask,
    mismatched_fields,
    strip_volatile,
    summarize,
    validate_app_name,
)
from .client import CapRoverClient, CapRoverError, NotSupportedError
from .config import Settings
from .logs import redact, runtime_log_text, select_lines, sort_by_timestamp

logger = logging.getLogger(__name__)

MAX_LOG_LINES = 500  # CapRover returns at most the last 500 runtime log lines
POLL_INTERVAL = 5.0
STABLE_SECONDS = 10.0
PROBE_TIMEOUT = 5.0
# Without the runtime API, give Swarm time to replace containers before probing over HTTP.
PROBE_GRACE = 15.0


class ForbiddenError(Exception):
    """The operation is disabled by configuration (read-only mode, protected app...)."""


@dataclass
class StoredPlan:
    plan_id: str
    app_name: str
    kind: str
    base_fingerprint: str
    desired: dict[str, Any]
    changes: list[str]
    warnings: list[str]
    restarts_containers: bool
    expires_at: float
    source_backup: str | None = None


@dataclass
class HealthResult:
    checked: bool
    healthy: bool | None = None
    detail: str = ""
    runtime: dict[str, Any] | None = field(default=None)

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "checked": self.checked,
            "healthy": self.healthy,
            "detail": self.detail,
        }
        if self.runtime is not None:
            out["runtime"] = _runtime_summary(self.runtime)
        return out


class CapRoverService:
    def __init__(
        self,
        settings: Settings,
        client: CapRoverClient,
        backups: BackupStore | None = None,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        probe_transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.settings = settings
        self.client = client
        self.backups = backups or BackupStore(settings.state_dir / "backups", settings.backup_keep)
        self._probe_http = httpx.AsyncClient(
            timeout=PROBE_TIMEOUT, follow_redirects=False, transport=probe_transport
        )
        self._plans: dict[str, StoredPlan] = {}
        self._app_locks: dict[str, asyncio.Lock] = {}
        self._sleep = sleep
        self._clock = clock

    # ------------------------------------------------------------------ read

    async def auth_status(self) -> dict[str, Any]:
        data = await self.client.list_app_definitions()
        return {
            **self.client.auth_status(),
            "connected": True,
            "rootDomain": data.get("rootDomain"),
            "appCount": len(data.get("appDefinitions", [])),
            "readOnly": self.settings.read_only,
            "protectedApps": sorted(self.settings.protected_apps),
        }

    async def list_apps(self) -> dict[str, Any]:
        data = await self.client.list_app_definitions()
        apps = []
        for app in data.get("appDefinitions", []):
            info = summarize(app, reveal_secrets=False)
            apps.append(
                {
                    "appName": info["appName"],
                    "instanceCount": info["instanceCount"],
                    "currentImage": info["currentImage"],
                    "hasPersistentData": info["hasPersistentData"],
                    "notExposeAsWebApp": info["notExposeAsWebApp"],
                    "isAppBuilding": info["isAppBuilding"],
                    "projectId": info["projectId"],
                    "domains": [d["domain"] for d in info["customDomains"]],
                    "envVarCount": len(info["envVars"]),
                    "protected": info["appName"] in self.settings.protected_apps,
                }
            )
        apps.sort(key=lambda a: a["appName"] or "")
        return {"rootDomain": data.get("rootDomain"), "count": len(apps), "apps": apps}

    async def list_projects(self, project: str | None = None) -> dict[str, Any]:
        data = await self.client.list_app_definitions()
        projects = await self.client.list_projects()
        return analyze_projects(
            data.get("appDefinitions", []),
            projects,
            data.get("rootDomain") or "",
            project,
        )

    async def get_app_config(self, app_name: str, reveal_secrets: bool = False) -> dict[str, Any]:
        validate_app_name(app_name)
        self._check_reveal(reveal_secrets)
        definition = await self.client.get_app_definition(app_name)
        return summarize(definition, reveal_secrets=reveal_secrets)

    async def get_app_status(self, app_name: str) -> dict[str, Any]:
        validate_app_name(app_name)
        definition = await self.client.get_app_definition(app_name)
        build = await self.client.get_build_status(app_name)
        result: dict[str, Any] = {
            "appName": app_name,
            "configuredInstances": int(definition.get("instanceCount") or 0),
            "isAppBuilding": bool(build.get("isAppBuilding")),
            "isBuildFailed": bool(build.get("isBuildFailed")),
        }
        try:
            runtime = await self.client.get_app_runtime(app_name)
            result["runtime"] = _runtime_summary(runtime, history=True)
        except NotSupportedError:
            result["runtime"] = None
            result["note"] = (
                "This CapRover version has no runtime status API; "
                "use caprover_get_app_logs to check the app"
            )
        return result

    async def get_app_logs(
        self,
        app_name: str,
        lines: int = 200,
        contains: str | None = None,
        redact_secrets: bool = True,
    ) -> dict[str, Any]:
        validate_app_name(app_name)
        if not redact_secrets:
            self._check_reveal(True)
        lines = max(1, min(int(lines), MAX_LOG_LINES))
        definition = await self.client.get_app_definition(app_name)
        text = runtime_log_text(await self.client.get_runtime_logs_hex(app_name))
        selected = select_lines(sort_by_timestamp(text.splitlines()), tail=lines, contains=contains)
        if redact_secrets:
            selected = redact(selected, [v for _, v in env_pairs(definition)])
        return {
            "appName": app_name,
            "lineCount": len(selected),
            "filter": contains,
            "secretsRedacted": redact_secrets,
            "note": f"CapRover returns at most the last {MAX_LOG_LINES} lines of the service",
            "lines": selected,
        }

    async def get_build_logs(self, app_name: str, lines: int = 200) -> dict[str, Any]:
        validate_app_name(app_name)
        lines = max(1, min(int(lines), 2000))
        build = await self.client.get_build_status(app_name)
        raw = (build.get("logs") or {}).get("lines") or []
        return {
            "appName": app_name,
            "isAppBuilding": bool(build.get("isAppBuilding")),
            "isBuildFailed": bool(build.get("isBuildFailed")),
            "lines": select_lines([str(line) for line in raw], tail=lines),
        }

    async def list_backups(self, app_name: str) -> dict[str, Any]:
        validate_app_name(app_name)
        return {"appName": app_name, "backups": self.backups.list(app_name)}

    # ------------------------------------------------------------------ plan

    async def plan_change(self, app_name: str, request: ChangeRequest) -> dict[str, Any]:
        self._check_writable(app_name)
        data = await self.client.list_app_definitions()
        apps = data.get("appDefinitions", [])
        current = next((a for a in apps if a.get("appName") == app_name), None)
        if current is None:
            raise ValidationError(f"App '{app_name}' does not exist")
        if current.get("isAppBuilding"):
            raise ValidationError(f"App '{app_name}' is building; wait for the build to finish")
        plan = build_plan(current, request, apps, max_instances=self.settings.max_instances)
        return self._store_plan(
            app_name,
            "change",
            current,
            plan.desired,
            plan.changes,
            plan.warnings,
            plan.restarts_containers,
        )

    async def plan_restore(self, app_name: str, backup_id: str) -> dict[str, Any]:
        self._check_writable(app_name)
        backup = self.backups.load(app_name, backup_id)
        if backup.get("appName") != app_name:
            raise ValidationError("Backup belongs to a different app")
        current = await self.client.get_app_definition(app_name)
        if current.get("isAppBuilding"):
            raise ValidationError(f"App '{app_name}' is building; wait for the build to finish")
        changes = _describe_diff(current, backup)
        if not changes:
            raise ValidationError("The app config already matches this backup")
        before, after = comparable_view(current), comparable_view(backup)
        restarts = any(
            before[k] != after[k] for k in ("envVars", "ports", "instanceCount", "volumes")
        )
        stored = self._store_plan(
            app_name, "restore", current, strip_volatile(backup), changes, [], restarts
        )
        self._plans[stored["plan_id"]].source_backup = backup_id
        return {**stored, "restoresBackup": backup_id}

    def _store_plan(
        self,
        app_name: str,
        kind: str,
        current: dict[str, Any],
        desired: dict[str, Any],
        changes: list[str],
        warnings: list[str],
        restarts: bool,
    ) -> dict[str, Any]:
        self._expire_plans()
        plan_id = secrets.token_hex(8)
        self._plans[plan_id] = StoredPlan(
            plan_id=plan_id,
            app_name=app_name,
            kind=kind,
            base_fingerprint=fingerprint(current),
            desired=desired,
            changes=changes,
            warnings=warnings,
            restarts_containers=restarts,
            expires_at=self._clock() + self.settings.plan_ttl,
        )
        return {
            "plan_id": plan_id,
            "appName": app_name,
            "changes": changes,
            "warnings": warnings,
            "restartsContainers": restarts,
            "expiresInSeconds": int(self.settings.plan_ttl),
            "nextStep": "Show these changes to the user. Only after they confirm, call "
            "caprover_apply_config_change with this plan_id.",
        }

    def _expire_plans(self) -> None:
        now = self._clock()
        for plan_id in [p for p, plan in self._plans.items() if plan.expires_at < now]:
            del self._plans[plan_id]

    # ----------------------------------------------------------------- apply

    async def apply_plan(self, plan_id: str, actor: str = "unknown") -> dict[str, Any]:
        self._expire_plans()
        plan = self._plans.pop(plan_id, None)
        if plan is None:
            raise ValidationError("Unknown or expired plan_id; create a new plan")
        self._check_writable(plan.app_name)
        lock = self._app_locks.setdefault(plan.app_name, asyncio.Lock())
        async with lock:
            logger.info(
                "Applying %s plan %s on %s by %s",
                plan.kind,
                plan_id,
                plan.app_name,
                actor,
            )
            result = await self._apply_locked(plan, actor)
            logger.info(
                "Plan %s on %s by %s: applied=%s rolledBack=%s",
                plan_id,
                plan.app_name,
                actor,
                result.get("applied"),
                result.get("rolledBack"),
            )
            return result

    async def _apply_locked(self, plan: StoredPlan, actor: str) -> dict[str, Any]:
        app = plan.app_name
        data = await self.client.list_app_definitions()
        current = next((a for a in data.get("appDefinitions", []) if a.get("appName") == app), None)
        if current is None:
            raise ValidationError(f"App '{app}' does not exist anymore")
        root_domain = data.get("rootDomain") or ""
        if fingerprint(current) != plan.base_fingerprint:
            raise ValidationError(
                f"App '{app}' config changed since the plan was made; create a new plan"
            )
        if current.get("isAppBuilding"):
            raise ValidationError(f"App '{app}' is building; wait for the build to finish")

        before_runtime = await self._runtime_or_none(app)
        probe_url_before = self._probe_url(app, current, root_domain)
        # Only hold the app to the HTTP check if it answered HTTP before the change.
        probe_ok_before = bool(probe_url_before) and (await self._probe_once(probe_url_before))[0]
        if before_runtime is not None:
            was_running = before_runtime.get("status") == "running"
        else:
            was_running = probe_ok_before
        backup_id = self.backups.save(
            app, current, reason=f"before {plan.kind} plan {plan.plan_id} by {actor}"
        )
        result: dict[str, Any] = {
            "plan_id": plan.plan_id,
            "appName": app,
            "appliedBy": actor,
            "backup_id": backup_id,
            "changes": plan.changes,
            "applied": False,
            "rolledBack": False,
        }

        try:
            await self.client.update_app_definition(plan.desired)
            update_error = None
        except CapRoverError as exc:
            update_error = str(exc)

        after = await self.client.get_app_definition(app)
        if update_error is not None:
            if not mismatched_fields(current, after):
                result["message"] = (
                    f"CapRover rejected the change, nothing was modified: {update_error}"
                )
                return result
            return await self._rollback(
                result,
                current,
                f"CapRover rejected the change after storing part of it: {update_error}",
            )

        mismatches = mismatched_fields(plan.desired, after)
        if mismatches:
            return await self._rollback(
                result,
                current,
                f"Stored config differs from what was sent: {', '.join(mismatches)}",
            )

        result["applied"] = True
        if before_runtime is not None:
            health = await self._wait_for_health(
                app, plan.desired, before_runtime, plan.restarts_containers
            )
            # Running tasks do not prove traffic reaches them (e.g. wrong container HTTP port).
            if health.healthy and probe_ok_before:
                probe = await self._probe_until_healthy(app, plan.desired, root_domain, grace=0)
                if probe.checked and probe.healthy is False:
                    health = HealthResult(
                        checked=True, healthy=False, detail=probe.detail, runtime=health.runtime
                    )
                elif probe.checked:
                    health.detail += f"; {probe.detail}"
        else:
            health = await self._probe_until_healthy(app, plan.desired, root_domain)
        result["health"] = health.as_dict()
        if health.healthy is False:
            if was_running:
                return await self._rollback(
                    result, current, f"App unhealthy after change: {health.detail}"
                )
            result["message"] = (
                f"Change applied but the app is not healthy ({health.detail}). It was not running "
                "normally before either, so no automatic rollback was done."
            )
            result["recentLogs"] = await self._recent_logs(app)
            return result

        result["message"] = "Change applied and verified"
        if not health.checked:
            result["message"] += (
                f" (stored config verified; app health not checked: {health.detail})"
            )
            result["recentLogs"] = await self._recent_logs(app)
        return result

    # ------------------------------------------------------- HTTP health probe

    def _probe_url(self, app: str, definition: dict[str, Any], root_domain: str) -> str | None:
        mode = self.settings.health_probe
        if mode == "off" or int(definition.get("instanceCount") or 0) == 0:
            return None
        if mode == "internal":
            port = int(definition.get("containerHttpPort") or 80)
            return f"http://srv-captain--{app}:{port}/"
        if definition.get("notExposeAsWebApp") or not root_domain:
            return None
        scheme = "https" if definition.get("hasDefaultSubDomainSsl") else "http"
        return f"{scheme}://{app}.{root_domain}/"

    async def _probe_once(self, url: str) -> tuple[bool, str]:
        """Up = any HTTP answer below 500 (nginx answers 502/503/504 when the container is down)."""
        try:
            resp = await self._probe_http.get(url)
        except httpx.HTTPError as exc:
            return False, type(exc).__name__
        return resp.status_code < 500, f"HTTP {resp.status_code}"

    async def _probe_until_healthy(
        self, app: str, desired: dict[str, Any], root_domain: str, grace: float = PROBE_GRACE
    ) -> HealthResult:
        url = self._probe_url(app, desired, root_domain)
        if url is None:
            reason = (
                "no runtime API on this CapRover, and the app is not reachable over HTTP "
                f"for probing (CAPROVER_HEALTH_PROBE={self.settings.health_probe})"
            )
            return HealthResult(checked=False, detail=reason)
        if grace:
            await self._sleep(grace)
        deadline = self._clock() + self.settings.verify_timeout
        ok_since: float | None = None
        while True:
            ok, detail = await self._probe_once(url)
            now = self._clock()
            if ok:
                ok_since = now if ok_since is None else ok_since
                if now - ok_since >= STABLE_SECONDS:
                    return HealthResult(checked=True, healthy=True, detail=f"GET {url} -> {detail}")
            else:
                ok_since = None
            if now >= deadline:
                return HealthResult(
                    checked=True,
                    healthy=False,
                    detail=f"GET {url} -> {detail} after {int(self.settings.verify_timeout)}s",
                )
            await self._sleep(POLL_INTERVAL)

    async def _rollback(
        self, result: dict[str, Any], previous: dict[str, Any], reason: str
    ) -> dict[str, Any]:
        app = result["appName"]
        logger.warning("Rolling back %s: %s", app, reason)
        result["rolledBack"] = True
        result["rollbackReason"] = reason
        try:
            await self.client.update_app_definition(strip_volatile(previous))
            restored = await self.client.get_app_definition(app)
            mismatches = mismatched_fields(previous, restored)
            result["rollback"] = {"ok": not mismatches, "mismatchedFields": mismatches}
        except CapRoverError as exc:
            result["rollback"] = {"ok": False, "error": str(exc)}
        if result["rollback"]["ok"]:
            result["message"] = f"Change reverted from backup {result['backup_id']}: {reason}"
        else:
            result["message"] = (
                f"ROLLBACK FAILED for {app}. Restore manually with caprover_plan_restore_backup "
                f"using backup_id {result['backup_id']}. Original problem: {reason}"
            )
        result["recentLogs"] = await self._recent_logs(app)
        return result

    async def _wait_for_health(
        self,
        app: str,
        desired: dict[str, Any],
        before: dict[str, Any] | None,
        expect_new_tasks: bool,
    ) -> HealthResult:
        if before is None:
            return HealthResult(checked=False, detail="runtime status API not available")
        want = int(desired.get("instanceCount") or 0)
        old_tasks = {t.get("taskId") for t in before.get("currentTasks") or []}
        deadline = self._clock() + self.settings.verify_timeout
        ok_since: float | None = None
        ok_tasks: set[str] = set()
        runtime: dict[str, Any] | None = None
        while True:
            runtime = await self._runtime_or_none(app)
            if runtime is None:
                return HealthResult(checked=False, detail="runtime status became unavailable")
            running = {
                t.get("taskId")
                for t in runtime.get("currentTasks") or []
                if t.get("state") == "running"
            }
            if want == 0:
                ok = not running
            else:
                fresh = not expect_new_tasks or not (running & old_tasks)
                ok = runtime.get("status") == "running" and len(running) >= want and fresh
            now = self._clock()
            if ok and running == ok_tasks and ok_since is not None:
                if now - ok_since >= STABLE_SECONDS or want == 0:
                    return HealthResult(
                        checked=True, healthy=True, detail="running", runtime=runtime
                    )
            elif ok:
                ok_since, ok_tasks = now, running
            else:
                ok_since, ok_tasks = None, set()
            if now >= deadline:
                failure = runtime.get("latestFailure") or {}
                detail = (
                    f"status={runtime.get('status')}, running={len(running)}/{want} "
                    f"after {int(self.settings.verify_timeout)}s"
                )
                if failure.get("error"):
                    detail += f", last failure: {failure['error']}"
                return HealthResult(checked=True, healthy=False, detail=detail, runtime=runtime)
            await self._sleep(POLL_INTERVAL)

    async def _runtime_or_none(self, app: str) -> dict[str, Any] | None:
        try:
            return await self.client.get_app_runtime(app)
        except NotSupportedError:
            return None

    async def _recent_logs(self, app: str) -> list[str]:
        try:
            return (await self.get_app_logs(app, lines=30))["lines"]
        except CapRoverError, ValidationError:
            return []

    # ---------------------------------------------------------------- guards

    def _check_writable(self, app_name: str) -> None:
        validate_app_name(app_name)
        if self.settings.read_only:
            raise ForbiddenError(
                "This MCP runs with CAPROVER_READ_ONLY=true; config changes are disabled"
            )
        if app_name in self.settings.protected_apps:
            raise ForbiddenError(f"App '{app_name}' is listed in CAPROVER_PROTECTED_APPS")

    def _check_reveal(self, reveal: bool) -> None:
        if reveal and not self.settings.allow_secret_reveal:
            raise ForbiddenError(
                "Showing secret values is disabled; set CAPROVER_ALLOW_SECRET_REVEAL=true to allow it"
            )


def _describe_diff(current: dict[str, Any], target: dict[str, Any]) -> list[str]:
    before, after = comparable_view(current), comparable_view(target)
    changes: list[str] = []
    old_env, new_env = dict(before["envVars"]), dict(after["envVars"])
    for key in sorted(set(old_env) | set(new_env)):
        if key not in new_env:
            changes.append(f"env {key}: removed")
        elif key not in old_env:
            changes.append(f"env {key}: added ({mask(new_env[key])})")
        elif old_env[key] != new_env[key]:
            changes.append(f"env {key}: value changed ({mask(new_env[key])})")
    secret_fields = {"appDeployToken", "httpAuth", "repoInfo"}
    for key in before:
        if key == "envVars" or before[key] == after[key]:
            continue
        if key in secret_fields:
            changes.append(f"{key}: changed")
        else:
            changes.append(f"{key}: {_short(before[key])} -> {_short(after[key])}")
    return changes


def _short(value: Any, limit: int = 120) -> str:
    text = repr(value)
    return text if len(text) <= limit else text[:limit] + "..."


def _runtime_summary(runtime: dict[str, Any], history: bool = False) -> dict[str, Any]:
    def task(t: dict[str, Any]) -> dict[str, Any]:
        return {
            "state": t.get("state"),
            "desiredState": t.get("desiredState"),
            "image": t.get("image"),
            "node": t.get("nodeName"),
            "since": t.get("stateChangedAt"),
            "error": t.get("error") or None,
            "exitCode": t.get("exitCode"),
        }

    out = {
        "status": runtime.get("status"),
        "desiredInstances": runtime.get("desiredInstances"),
        "runningInstances": runtime.get("runningInstances"),
        "currentTasks": [task(t) for t in runtime.get("currentTasks") or []],
        "latestFailure": runtime.get("latestFailure"),
        "error": runtime.get("error"),
    }
    if history:
        out["taskHistory"] = [task(t) for t in (runtime.get("taskHistory") or [])[:5]]
    return out
