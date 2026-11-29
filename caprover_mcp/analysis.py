"""Group apps by CapRover project and flag likely config problems.

Env var values are inspected to find links between apps, but only key names are reported.
"""

from __future__ import annotations

import re
from typing import Any

from .changes import env_pairs, summarize

INTERNAL_HOST_RE = re.compile(r"srv-captain--([a-z0-9][a-z0-9-]*[a-z0-9]|[a-z0-9])")
NO_PROJECT = "(no project)"
# Env vars baked into browser bundles must use public URLs.
BROWSER_ENV_PREFIXES = (
    "NEXT_PUBLIC_",
    "VITE_",
    "REACT_APP_",
    "PUBLIC_",
    "NUXT_PUBLIC_",
)
DATABASE_IMAGE_RE = re.compile(
    r"(^|/)(postgres|postgis|mysql|mariadb|mongo|redis|valkey)[:@]|^(postgres|mysql|mariadb|mongo|redis|valkey)$"
)


def _project_paths(projects: list[dict[str, Any]]) -> dict[str, str]:
    by_id = {p.get("id"): p for p in projects}
    paths: dict[str, str] = {}
    for pid in by_id:
        names, seen, cur = [], set(), by_id.get(pid)
        while cur and cur.get("id") not in seen:
            seen.add(cur.get("id"))
            names.append(cur.get("name") or cur.get("id"))
            cur = by_id.get(cur.get("parentProjectId"))
        paths[pid] = " / ".join(reversed(names))
    return paths


def _has_ssl(app: dict[str, Any]) -> bool:
    return bool(app.get("hasDefaultSubDomainSsl")) or any(
        d.get("hasSsl") for d in app.get("customDomain") or []
    )


def analyze_app(
    app: dict[str, Any], app_names: set[str], root_domain: str
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    name = app.get("appName", "")
    info = summarize(app, reveal_secrets=False)
    findings: list[dict[str, str]] = []

    def flag(level: str, message: str) -> None:
        item = {"app": name, "level": level, "message": message}
        if item not in findings:
            findings.append(item)

    depends_on: set[str] = set()
    for key, value in env_pairs(app):
        for target in INTERNAL_HOST_RE.findall(value):
            if target == name:
                continue
            depends_on.add(target)
            if target not in app_names:
                flag(
                    "error",
                    f"env {key} points to srv-captain--{target}, but no app '{target}' exists",
                )
        if (
            root_domain
            and root_domain in value
            and "srv-captain--" not in value
            and not key.startswith(BROWSER_ENV_PREFIXES)
        ):
            flag(
                "warning",
                f"env {key} uses a public *.{root_domain} URL; services should call each other "
                "at http://srv-captain--<app>:<port>",
            )

    running = info["instanceCount"] > 0
    public = not info["notExposeAsWebApp"]
    is_database = bool(DATABASE_IMAGE_RE.search(info["currentImage"] or ""))
    if not running:
        flag("info", "stopped (instanceCount=0)")
    if is_database and public:
        flag(
            "warning",
            "database exposed as a web app; enable 'Do not expose as web app'",
        )
    elif running and public and not _has_ssl(app):
        flag("warning", "public web app without HTTPS (enable HTTPS, then Force HTTPS)")
    elif running and public and _has_ssl(app) and not info["forceSsl"]:
        flag("info", "HTTPS is enabled but Force HTTPS is off")
    if info["hasPersistentData"] and not info["volumes"]:
        flag("info", "has persistent data enabled but no volumes")
    if info["ports"]:
        ports = ", ".join(str(p["hostPort"]) for p in info["ports"])
        if is_database:
            flag(
                "warning",
                f"database port published on the host ({ports}): reachable from the internet unless firewalled",
            )
        else:
            flag("info", f"host ports published: {ports}")

    row = {
        "appName": name,
        "instanceCount": info["instanceCount"],
        "state": "running" if running else "stopped",
        "exposure": "public" if public else "internal",
        "https": _has_ssl(app),
        "image": info["currentImage"],
        "persistent": info["hasPersistentData"],
        "domains": [f"{name}.{root_domain}"] if public and root_domain else [],
        "envVarCount": len(info["envVars"]),
        "dependsOn": sorted(depends_on),
    }
    row["domains"] += [d["domain"] for d in info["customDomains"]]
    return row, findings


def analyze_projects(
    apps: list[dict[str, Any]],
    projects: list[dict[str, Any]],
    root_domain: str,
    project_filter: str | None = None,
) -> dict[str, Any]:
    paths = _project_paths(projects)
    app_names = {a.get("appName", "") for a in apps}
    project_of = {a.get("appName", ""): a.get("projectId") or "" for a in apps}

    groups: dict[str, dict[str, Any]] = {}
    for project in projects:
        groups[project["id"]] = {
            "id": project["id"],
            "name": project.get("name"),
            "path": paths.get(project["id"]),
            "description": project.get("description") or "",
            "parentProjectId": project.get("parentProjectId") or None,
            "apps": [],
            "findings": [],
        }
    groups[""] = {
        "id": None,
        "name": NO_PROJECT,
        "path": NO_PROJECT,
        "apps": [],
        "findings": [],
    }

    for app in sorted(apps, key=lambda a: a.get("appName", "")):
        pid = app.get("projectId") or ""
        group = groups.get(pid) or groups[""]
        row, findings = analyze_app(app, app_names, root_domain)
        row["crossProjectDependencies"] = sorted(
            d for d in row["dependsOn"] if d in project_of and project_of[d] != pid
        )
        group["apps"].append(row)
        group["findings"].extend(findings)

    result = []
    for group in groups.values():
        if not group["apps"] and group["id"] is None:
            continue
        rows = group["apps"]
        group["summary"] = {
            "apps": len(rows),
            "running": sum(1 for r in rows if r["state"] == "running"),
            "stopped": sum(1 for r in rows if r["state"] == "stopped"),
            "public": sum(1 for r in rows if r["exposure"] == "public"),
            "internal": sum(1 for r in rows if r["exposure"] == "internal"),
            "persistent": sum(1 for r in rows if r["persistent"]),
            "errors": sum(1 for f in group["findings"] if f["level"] == "error"),
            "warnings": sum(1 for f in group["findings"] if f["level"] == "warning"),
        }
        result.append(group)

    if project_filter:
        wanted = project_filter.strip().lower()
        result = [
            g
            for g in result
            if (g["id"] or "").lower() == wanted
            or (g["name"] or "").lower() == wanted
            or (g["path"] or "").lower().startswith(wanted)
        ]
    result.sort(key=lambda g: (g["id"] is None, g["path"] or ""))
    return {
        "rootDomain": root_domain,
        "projectCount": sum(1 for g in result if g["id"] is not None),
        "appCount": sum(len(g["apps"]) for g in result),
        "projects": result,
    }
