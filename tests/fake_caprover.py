"""In-memory CapRover API, modelled on caprover/caprover src/routes + handlers.

Notably POST /appDefinitions/update resets every omitted field like the real server does, so a
client that sends partial definitions loses env vars and gets instanceCount=0 in tests too.
"""

from __future__ import annotations

import base64
import copy
import json
import time
from collections.abc import Callable
from typing import Any

import httpx

from caprover_mcp.client import totp


def make_jwt(exp: float) -> str:
    def b64(obj: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")

    return f"{b64({'alg': 'HS256'})}.{b64({'exp': int(exp), 'n': time.time_ns()})}.sig"


def docker_frames(*chunks: tuple[int, str]) -> bytes:
    out = b""
    for stream, text in chunks:
        payload = text.encode()
        out += bytes([stream, 0, 0, 0]) + len(payload).to_bytes(4, "big") + payload
    return out


def app_definition(name: str, **overrides: Any) -> dict[str, Any]:
    base = {
        "appName": name,
        "projectId": "",
        "description": "",
        "hasPersistentData": False,
        "instanceCount": 1,
        "captainDefinitionRelativeFilePath": "./captain-definition",
        "networks": ["captain-overlay-network"],
        "envVars": [{"key": "DATABASE_URL", "value": "postgres://user:s3cretpass@db/app"}],
        "volumes": [],
        "ports": [],
        "tags": [],
        "nodeId": "",
        "notExposeAsWebApp": False,
        "containerHttpPort": 8000,
        "forceSsl": True,
        "websocketSupport": False,
        "hasDefaultSubDomainSsl": True,
        "customDomain": [],
        "redirectDomain": "",
        "preDeployFunction": "",
        "serviceUpdateOverride": "",
        "appDeployTokenConfig": {"enabled": True, "appDeployToken": "deploytoken123"},
        "deployedVersion": 3,
        "versions": [
            {
                "version": 3,
                "deployedImageName": f"ghcr.io/org/{name}:abc1234",
                "timeStamp": "t",
            }
        ],
    }
    base.update(overrides)
    return base


class FakeCapRover:
    def __init__(self, password: str = "pw", otp_secret: str | None = None):
        self.password = password
        self.otp_secret = otp_secret
        self.apps: dict[str, dict[str, Any]] = {}
        self.projects: list[dict[str, Any]] = []
        self.valid_tokens: set[str] = set()
        self.login_count = 0
        self.update_bodies: list[dict[str, Any]] = []
        self.runtime_supported = True
        self.logs: dict[str, bytes] = {}
        self.build_lines: dict[str, list[str]] = {}
        # Decides whether new containers stay up after an update: f(definition) -> bool
        self.healthy: Callable[[dict[str, Any]], bool] = lambda d: True
        self.tasks: dict[str, list[dict[str, Any]]] = {}
        self.fail_update_after_store: str | None = None
        self._task_seq = 0

    def add_app(self, definition: dict[str, Any]) -> None:
        name = definition["appName"]
        self.apps[name] = copy.deepcopy(definition)
        self._restart(name)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    # ---------------------------------------------------------------- tasks

    def _restart(self, name: str) -> None:
        app = self.apps[name]
        tasks = []
        for slot in range(int(app.get("instanceCount") or 0)):
            self._task_seq += 1
            ok = self.healthy(app)
            tasks.append(
                {
                    "taskId": f"task{self._task_seq}",
                    "slot": slot + 1,
                    "state": "running" if ok else "failed",
                    "desiredState": "running",
                    "error": None if ok else "task: non-zero exit (1)",
                }
            )
        self.tasks[name] = tasks

    def runtime(self, name: str) -> dict[str, Any]:
        tasks = self.tasks.get(name, [])
        want = int(self.apps[name].get("instanceCount") or 0)
        running = sum(1 for t in tasks if t["state"] == "running")
        failed = [t for t in tasks if t["state"] == "failed"]
        status = "stopped" if want == 0 else "running" if running >= want else "degraded"
        return {
            "appName": name,
            "status": status,
            "desiredInstances": want,
            "runningInstances": running,
            "currentTasks": tasks,
            "latestFailure": {
                "taskId": failed[0]["taskId"],
                "error": failed[0]["error"],
            }
            if failed
            else None,
            "error": None,
            "taskHistory": [],
        }

    # -------------------------------------------------------------- routing

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if not path.startswith("/api/v2/"):
            return httpx.Response(404, text="<html>not found</html>")
        route = path[len("/api/v2") :]
        if route == "/login" and request.method == "POST":
            return self._login(json.loads(request.content))
        if request.headers.get("x-captain-auth") not in self.valid_tokens:
            return self._reply(1106, "Auth token corrupted")
        body = json.loads(request.content) if request.content else None

        if route == "/user/apps/appDefinitions" and request.method == "GET":
            apps = []
            for name, app in self.apps.items():
                item = copy.deepcopy(app)
                item["appName"] = name
                item["isAppBuilding"] = False
                apps.append(item)
            return self._reply(100, "ok", {"appDefinitions": apps, "rootDomain": "cr.example.com"})
        if route == "/user/projects" and request.method == "GET":
            return self._reply(100, "ok", {"projects": self.projects})
        if route == "/user/apps/appDefinitions/update" and request.method == "POST":
            return self._update(body)
        if route.startswith("/user/apps/appData/"):
            rest = route[len("/user/apps/appData/") :]
            name, _, suffix = rest.partition("/")
            if name not in self.apps:
                return self._reply(1000, f"App ({name}) could not be found")
            if suffix == "logs":
                raw = self.logs.get(name, b"")
                encoding = request.url.params.get("encoding")
                text = raw.hex() if encoding == "hex" else raw.decode("ascii", "replace")
                return self._reply(100, "ok", {"logs": text})
            return self._reply(
                100,
                "ok",
                {
                    "isAppBuilding": False,
                    "isBuildFailed": False,
                    "logs": {
                        "lines": self.build_lines.get(name, []),
                        "firstLineNumber": 0,
                    },
                },
            )
        if route.startswith("/user/apps/runtime/"):
            if not self.runtime_supported:
                return httpx.Response(404, text="Cannot GET")
            name = route[len("/user/apps/runtime/") :]
            return self._reply(100, "ok", self.runtime(name))
        return httpx.Response(404, text="Cannot " + request.method)

    def _reply(self, status: int, description: str, data: Any = None) -> httpx.Response:
        return httpx.Response(
            200, json={"status": status, "description": description, "data": data}
        )

    def _login(self, body: dict[str, Any]) -> httpx.Response:
        self.login_count += 1
        if self.otp_secret and not body.get("otpToken"):
            return self._reply(1114, "Enter OTP token as well")
        if body.get("password") != self.password:
            return self._reply(1105, "Password is incorrect.")
        if self.otp_secret and body["otpToken"] != totp(self.otp_secret):
            return self._reply(1105, "OTP is incorrect.")
        token = make_jwt(time.time() + 480 * 3600)
        self.valid_tokens.add(token)
        return self._reply(100, "Login succeeded", {"token": token})

    def _update(self, body: dict[str, Any]) -> httpx.Response:
        self.update_bodies.append(copy.deepcopy(body))
        name = body.get("appName")
        if name not in self.apps:
            return self._reply(1000, f"App ({name}) could not be found")
        existing = self.apps[name]
        volumes = body.get("volumes") or []
        if volumes and not existing.get("hasPersistentData"):
            return self._reply(1108, "Cannot set volumes for a non-persistent container!")
        if body.get("forceSsl") and not existing.get("hasDefaultSubDomainSsl"):
            return self._reply(1108, "Cannot force SSL without at least one SSL-enabled domain!")
        for p in body.get("ports") or []:
            if not (0 < int(p["hostPort"]) < 65535):
                return self._reply(1110, "Invalid ports")

        token_cfg = body.get("appDeployTokenConfig") or {"enabled": False}
        stored = dict(existing)
        stored.update(
            {
                "projectId": f"{body.get('projectId') or ''}",
                "description": f"{body.get('description') or ''}",
                "instanceCount": int(body.get("instanceCount") or 0),
                "captainDefinitionRelativeFilePath": body.get("captainDefinitionRelativeFilePath")
                or "",
                "envVars": body.get("envVars") or [],
                "volumes": volumes,
                "tags": body.get("tags") or [],
                "nodeId": f"{body.get('nodeId') or ''}",
                "notExposeAsWebApp": bool(body.get("notExposeAsWebApp")),
                "containerHttpPort": int(body.get("containerHttpPort") or 80),
                "forceSsl": bool(body.get("forceSsl")),
                "ports": body.get("ports") or [],
                "customNginxConfig": f"{body.get('customNginxConfig') or ''}",
                "redirectDomain": f"{body.get('redirectDomain') or ''}",
                "preDeployFunction": f"{body.get('preDeployFunction') or ''}",
                "serviceUpdateOverride": f"{body.get('serviceUpdateOverride') or ''}",
                "websocketSupport": bool(body.get("websocketSupport")),
                "appDeployTokenConfig": {
                    "enabled": bool(token_cfg.get("enabled")),
                    "appDeployToken": token_cfg.get("appDeployToken")
                    if token_cfg.get("enabled")
                    else None,
                },
            }
        )
        if body.get("httpAuth") and body["httpAuth"].get("user"):
            stored["httpAuth"] = {
                "user": body["httpAuth"]["user"],
                "passwordHashed": body["httpAuth"].get("passwordHashed"),
            }
        else:
            stored.pop("httpAuth", None)
        self.apps[name] = stored
        if self.fail_update_after_store:
            message, self.fail_update_after_store = self.fail_update_after_store, None
            return self._reply(1000, message)
        self._restart(name)
        return self._reply(100, "Updated App Definition Saved")
