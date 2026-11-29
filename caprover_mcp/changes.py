"""Validate and compute app config changes without talking to CapRover.

CapRover's POST /appDefinitions/update resets every field missing from the body (env vars become
empty, instanceCount becomes 0, the App Token is disabled...). So a change is always built as
"current full definition + the requested edits" and sent whole, exactly as the dashboard does.
Only a small set of fields can be edited; everything else is carried over untouched.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

APP_NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?$")
ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
MAX_ENV_VALUE_LENGTH = 32_768
MAX_DESCRIPTION_LENGTH = 2_000
# Host ports CapRover/Docker Swarm need: nginx, captain dashboard, registry, swarm control/overlay.
RESERVED_HOST_PORTS = frozenset({80, 443, 996, 2377, 3000, 4789, 7946})
# Computed by CapRover on read, not part of the stored definition.
VOLATILE_FIELDS = ("isAppBuilding",)


class ValidationError(ValueError):
    pass


@dataclass
class ChangeRequest:
    set_env: dict[str, str] | None = None
    unset_env: list[str] | None = None
    instance_count: int | None = None
    container_http_port: int | None = None
    not_expose_as_web_app: bool | None = None
    force_ssl: bool | None = None
    websocket_support: bool | None = None
    description: str | None = None
    ports: list[dict[str, Any]] | None = None  # full replacement of port mappings


@dataclass
class Plan:
    desired: dict[str, Any]
    changes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    restarts_containers: bool = False


def validate_app_name(app_name: str) -> str:
    if not isinstance(app_name, str) or not APP_NAME_RE.match(app_name):
        raise ValidationError(
            f"Invalid app name {app_name!r}: use lowercase letters, digits and '-'"
        )
    return app_name


def strip_volatile(definition: dict[str, Any]) -> dict[str, Any]:
    clean = copy.deepcopy(definition)
    for key in VOLATILE_FIELDS:
        clean.pop(key, None)
    return clean


def fingerprint(definition: dict[str, Any]) -> str:
    canonical = json.dumps(strip_volatile(definition), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def mask(value: Any) -> str:
    return f"<hidden: {len(str(value))} chars>"


def env_pairs(definition: dict[str, Any]) -> list[tuple[str, str]]:
    return [
        (
            str(item.get("key", "")),
            "" if item.get("value") is None else str(item.get("value")),
        )
        for item in definition.get("envVars") or []
    ]


def _ports(definition: dict[str, Any]) -> list[tuple[int, int]]:
    return sorted(
        (int(p.get("hostPort") or 0), int(p.get("containerPort") or 0))
        for p in definition.get("ports") or []
    )


def _has_ssl_domain(definition: dict[str, Any]) -> bool:
    if definition.get("hasDefaultSubDomainSsl"):
        return True
    return any(d.get("hasSsl") for d in definition.get("customDomain") or [])


def _port(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int | str):
        raise ValidationError(f"{name} must be an integer")
    try:
        port = int(value)
    except ValueError as exc:
        raise ValidationError(f"{name} must be an integer") from exc
    if not 0 < port < 65535:
        raise ValidationError(f"{name} must be between 1 and 65534, got {port}")
    return port


def build_plan(
    current: dict[str, Any],
    request: ChangeRequest,
    all_apps: list[dict[str, Any]],
    *,
    max_instances: int,
) -> Plan:
    """Return the full definition to send plus a masked, human-readable list of changes."""
    app_name = current.get("appName", "")
    desired = strip_volatile(current)
    plan = Plan(desired=desired)

    _apply_env(desired, request, plan)

    if request.instance_count is not None:
        count = request.instance_count
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValidationError("instance_count must be an integer >= 0")
        if count > max_instances:
            raise ValidationError(
                f"instance_count {count} exceeds CAPROVER_MAX_INSTANCES={max_instances}"
            )
        if current.get("hasPersistentData") and count > 1:
            raise ValidationError(
                "Apps with persistent data are pinned to one node and share their volumes; "
                "instance_count must be 0 or 1"
            )
        old = int(current.get("instanceCount") or 0)
        if count != old:
            desired["instanceCount"] = count
            plan.changes.append(f"instanceCount: {old} -> {count}")
            plan.restarts_containers = True
            if count == 0:
                plan.warnings.append("instance_count=0 stops the app (no container will run)")

    if request.container_http_port is not None:
        port = _port(request.container_http_port, "container_http_port")
        old = int(current.get("containerHttpPort") or 80)
        if port != old:
            desired["containerHttpPort"] = port
            plan.changes.append(f"containerHttpPort: {old} -> {port}")
            plan.warnings.append(
                f"nginx will proxy to port {port}; if the container does not listen there, "
                "the app's domain returns 502"
            )

    for attr, key, label in (
        ("not_expose_as_web_app", "notExposeAsWebApp", "notExposeAsWebApp"),
        ("force_ssl", "forceSsl", "forceSsl"),
        ("websocket_support", "websocketSupport", "websocketSupport"),
    ):
        value = getattr(request, attr)
        if value is None:
            continue
        if not isinstance(value, bool):
            raise ValidationError(f"{attr} must be true or false")
        old = bool(current.get(key))
        if value != old:
            desired[key] = value
            plan.changes.append(f"{label}: {old} -> {value}")

    if request.force_ssl and not _has_ssl_domain(current):
        raise ValidationError(
            "force_ssl needs at least one domain with HTTPS enabled; enable HTTPS first"
        )
    if request.not_expose_as_web_app and not current.get("notExposeAsWebApp"):
        domains = [d.get("publicDomain") for d in current.get("customDomain") or []]
        plan.warnings.append(
            "The app will no longer be reachable through its public domain(s)"
            + (f": {', '.join(domains)}" if domains else "")
        )

    if request.description is not None:
        if not isinstance(request.description, str):
            raise ValidationError("description must be a string")
        if len(request.description) > MAX_DESCRIPTION_LENGTH:
            raise ValidationError(f"description is longer than {MAX_DESCRIPTION_LENGTH} chars")
        if request.description != (current.get("description") or ""):
            desired["description"] = request.description
            plan.changes.append("description updated")

    if request.ports is not None:
        _apply_ports(desired, current, request.ports, all_apps, app_name, plan)

    if not plan.changes:
        raise ValidationError("The requested values are identical to the current config")
    # Observed on CapRover 1.14: every save redeploys the service, whatever field changed.
    if int(current.get("instanceCount") or 0) == 1 and desired.get("instanceCount", 1) == 1:
        plan.warnings.append(
            "CapRover restarts the container on every config save; with 1 instance the app is "
            "down for a few seconds"
        )
    return plan


def _apply_env(desired: dict[str, Any], request: ChangeRequest, plan: Plan) -> None:
    set_env = request.set_env or {}
    unset_env = list(request.unset_env or [])
    if not set_env and not unset_env:
        return
    if not isinstance(set_env, dict):
        raise ValidationError("set_env must be an object of KEY: value")

    for key, value in set_env.items():
        if not isinstance(key, str) or not ENV_KEY_RE.match(key):
            raise ValidationError(
                f"Invalid env var name {key!r}: use letters, digits and '_', not starting with a digit"
            )
        if not isinstance(value, str):
            raise ValidationError(f"Value of {key} must be a string")
        if "\x00" in value:
            raise ValidationError(f"Value of {key} contains a NUL byte")
        if len(value) > MAX_ENV_VALUE_LENGTH:
            raise ValidationError(f"Value of {key} is longer than {MAX_ENV_VALUE_LENGTH} chars")

    overlap = set(set_env) & set(unset_env)
    if overlap:
        raise ValidationError(f"Keys both set and unset: {', '.join(sorted(overlap))}")

    current_pairs = env_pairs(desired)
    current_keys = {k for k, _ in current_pairs}
    missing = [k for k in unset_env if k not in current_keys]
    if missing:
        raise ValidationError(f"Cannot unset missing env var(s): {', '.join(missing)}")

    counts: dict[str, int] = {}
    for key, _ in current_pairs:
        counts[key] = counts.get(key, 0) + 1

    new_items: list[dict[str, str]] = []
    for key, value in current_pairs:
        if key in unset_env:
            continue
        if key in set_env:
            value = set_env[key]
        new_items.append({"key": key, "value": value})
    for key, value in set_env.items():
        if key not in current_keys:
            new_items.append({"key": key, "value": value})

    old_values = dict(current_pairs)
    for key, value in set_env.items():
        if key not in current_keys:
            plan.changes.append(f"env {key}: added ({mask(value)})")
        elif old_values[key] != value or counts[key] > 1:
            plan.changes.append(f"env {key}: value changed ({mask(value)})")
        if counts.get(key, 0) > 1:
            plan.warnings.append(f"env {key} appeared {counts[key]} times; all are set")
    for key in unset_env:
        plan.changes.append(f"env {key}: removed")

    if [(i["key"], i["value"]) for i in new_items] != current_pairs:
        desired["envVars"] = new_items
        plan.restarts_containers = True


def _apply_ports(
    desired: dict[str, Any],
    current: dict[str, Any],
    ports: list[dict[str, Any]],
    all_apps: list[dict[str, Any]],
    app_name: str,
    plan: Plan,
) -> None:
    if not isinstance(ports, list):
        raise ValidationError("ports must be a list of {hostPort, containerPort}")
    used_elsewhere: dict[int, str] = {}
    for app in all_apps:
        if app.get("appName") == app_name:
            continue
        for host, _ in _ports(app):
            used_elsewhere[host] = app.get("appName", "?")

    normalized: list[dict[str, int]] = []
    seen: set[int] = set()
    for idx, item in enumerate(ports):
        if not isinstance(item, dict):
            raise ValidationError(f"ports[{idx}] must be an object")
        host = _port(item.get("hostPort"), f"ports[{idx}].hostPort")
        container = _port(item.get("containerPort"), f"ports[{idx}].containerPort")
        if host in RESERVED_HOST_PORTS:
            raise ValidationError(
                f"Host port {host} is used by CapRover/Docker Swarm and cannot be mapped"
            )
        if host in seen:
            raise ValidationError(f"Host port {host} is mapped twice")
        if host in used_elsewhere:
            raise ValidationError(
                f"Host port {host} is already mapped by app {used_elsewhere[host]}"
            )
        seen.add(host)
        normalized.append({"hostPort": host, "containerPort": container})

    old = _ports(current)
    new = sorted((p["hostPort"], p["containerPort"]) for p in normalized)
    if old != new:
        desired["ports"] = normalized
        fmt = ", ".join(f"{h}:{c}" for h, c in new) or "none"
        plan.changes.append(f"ports: {', '.join(f'{h}:{c}' for h, c in old) or 'none'} -> {fmt}")
        plan.restarts_containers = True
        if new:
            plan.warnings.append("Mapped host ports are reachable from outside unless firewalled")


def comparable_view(definition: dict[str, Any]) -> dict[str, Any]:
    """Fields CapRover stores, normalized so a sent definition can be compared to the stored one."""
    token_cfg = definition.get("appDeployTokenConfig") or {}
    http_auth = definition.get("httpAuth") or {}
    repo = (definition.get("appPushWebhook") or {}).get("repoInfo") or {}
    return {
        "envVars": env_pairs(definition),
        "instanceCount": int(definition.get("instanceCount") or 0),
        "containerHttpPort": int(definition.get("containerHttpPort") or 80),
        "notExposeAsWebApp": bool(definition.get("notExposeAsWebApp")),
        "forceSsl": bool(definition.get("forceSsl")),
        "websocketSupport": bool(definition.get("websocketSupport")),
        "description": definition.get("description") or "",
        "ports": _ports(definition),
        "volumes": sorted(
            (
                v.get("containerPath") or "",
                v.get("volumeName") or "",
                v.get("hostPath") or "",
            )
            for v in definition.get("volumes") or []
        ),
        "appDeployToken": (
            bool(token_cfg.get("enabled")),
            (token_cfg.get("appDeployToken") or "") if token_cfg.get("enabled") else "",
        ),
        "customNginxConfig": definition.get("customNginxConfig") or "",
        "serviceUpdateOverride": (definition.get("serviceUpdateOverride") or "").strip(),
        "preDeployFunction": definition.get("preDeployFunction") or "",
        "httpAuth": (http_auth.get("user") or "", http_auth.get("passwordHashed") or "")
        if http_auth.get("user")
        else None,
        "repoInfo": (
            repo.get("repo") or "",
            repo.get("branch") or "",
            repo.get("user") or "",
        ),
        "redirectDomain": definition.get("redirectDomain") or "",
        "projectId": definition.get("projectId") or "",
        "tags": sorted(t.get("tagName", "") for t in definition.get("tags") or []),
    }


def mismatched_fields(expected: dict[str, Any], actual: dict[str, Any]) -> list[str]:
    want, got = comparable_view(expected), comparable_view(actual)
    return [key for key in want if want[key] != got[key]]


def summarize(definition: dict[str, Any], *, reveal_secrets: bool) -> dict[str, Any]:
    versions = definition.get("versions") or []
    deployed = definition.get("deployedVersion")
    current_image = next(
        (v.get("deployedImageName") for v in versions if v.get("version") == deployed),
        None,
    )
    http_auth = definition.get("httpAuth") or {}
    repo = (definition.get("appPushWebhook") or {}).get("repoInfo") or {}
    return {
        "appName": definition.get("appName"),
        "description": definition.get("description") or "",
        "projectId": definition.get("projectId") or None,
        "isAppBuilding": bool(definition.get("isAppBuilding")),
        "hasPersistentData": bool(definition.get("hasPersistentData")),
        "instanceCount": int(definition.get("instanceCount") or 0),
        "containerHttpPort": int(definition.get("containerHttpPort") or 80),
        "notExposeAsWebApp": bool(definition.get("notExposeAsWebApp")),
        "forceSsl": bool(definition.get("forceSsl")),
        "websocketSupport": bool(definition.get("websocketSupport")),
        "hasDefaultSubDomainSsl": bool(definition.get("hasDefaultSubDomainSsl")),
        "customDomains": [
            {"domain": d.get("publicDomain"), "hasSsl": bool(d.get("hasSsl"))}
            for d in definition.get("customDomain") or []
        ],
        "envVars": {
            key: (value if reveal_secrets else mask(value)) for key, value in env_pairs(definition)
        },
        "envVarsMasked": not reveal_secrets,
        "ports": [{"hostPort": h, "containerPort": c} for h, c in _ports(definition)],
        "volumes": [
            {
                "containerPath": v.get("containerPath"),
                **({"hostPath": v["hostPath"]} if v.get("hostPath") else {}),
                **({"volumeName": v["volumeName"]} if v.get("volumeName") else {}),
            }
            for v in definition.get("volumes") or []
        ],
        "nodeId": definition.get("nodeId") or None,
        "tags": [t.get("tagName") for t in definition.get("tags") or []],
        "deployedVersion": deployed,
        "currentImage": current_image,
        "recentVersions": [
            {
                "version": v.get("version"),
                "image": v.get("deployedImageName"),
                "gitHash": v.get("gitHash") or None,
                "timeStamp": v.get("timeStamp"),
            }
            for v in versions[-5:]
        ],
        "appDeployTokenEnabled": bool(
            (definition.get("appDeployTokenConfig") or {}).get("enabled")
        ),
        "httpAuthUser": http_auth.get("user") or None,
        "gitRepo": {"repo": repo.get("repo"), "branch": repo.get("branch")}
        if repo.get("repo")
        else None,
        "redirectDomain": definition.get("redirectDomain") or None,
        "readOnlyAdvanced": {
            "customNginxConfig": definition.get("customNginxConfig") or None,
            "serviceUpdateOverride": definition.get("serviceUpdateOverride") or None,
            "preDeployFunction": definition.get("preDeployFunction") or None,
        },
    }
