"""MCP tools and transports (stdio for local clients, streamable HTTP + bearer token on a server)."""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Awaitable
from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.requests import Request
from starlette.responses import JSONResponse

from . import __version__
from .changes import ChangeRequest, ValidationError
from .client import CapRoverClient, CapRoverError
from .config import ConfigError, Settings
from .service import CapRoverService, ForbiddenError

logger = logging.getLogger(__name__)

INSTRUCTIONS = """\
Manage apps on one CapRover server.

Reading: caprover_list_apps, caprover_get_app_config, caprover_get_app_status,
caprover_get_app_logs (runtime) and caprover_get_build_logs. Env var values are masked.

Changing config is always two steps:
1. caprover_plan_config_change (or caprover_plan_restore_backup) validates the request and
   returns a plan_id with the list of changes and warnings. Nothing is changed yet.
2. Show the changes and warnings to the user and wait for their explicit confirmation, then call
   caprover_apply_config_change with the plan_id.
Apply backs up the current config, sends the full definition, verifies what CapRover stored,
waits for the app to run again, and rolls back automatically if any check fails.
"""

READ = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
PLAN = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True)

AppName = Annotated[str, Field(description="CapRover app name, e.g. 'my-api'")]


def _actor(settings: Settings, ctx: Context | None) -> str:
    """Who is calling: the token's user over HTTP (already verified by the middleware)."""
    headers = ctx.headers if ctx is not None else None
    if headers is None:
        return "stdio"
    return settings.user_for_bearer(headers.get("authorization")) or "unknown"


async def _run(call: Awaitable[dict[str, Any]]) -> dict[str, Any]:
    try:
        return await call
    except (ValidationError, ForbiddenError, CapRoverError) as exc:
        raise ToolError(str(exc)) from exc


def create_server(settings: Settings, service: CapRoverService | None = None) -> MCPServer:
    svc = service or CapRoverService(settings, CapRoverClient(settings))
    mcp = MCPServer(
        name="caprover",
        title="CapRover",
        version=__version__,
        instructions=INSTRUCTIONS,
    )

    @mcp.tool(annotations=READ)
    async def caprover_auth_status() -> dict[str, Any]:
        """Check the connection to CapRover and how the MCP is authenticated (no secrets shown)."""
        return await _run(svc.auth_status())

    @mcp.tool(annotations=READ)
    async def caprover_list_apps() -> dict[str, Any]:
        """List all apps with instance count, current image, domains and build state."""
        return await _run(svc.list_apps())

    @mcp.tool(annotations=READ)
    async def caprover_list_projects(
        project: Annotated[
            str | None,
            Field(description="Only this project (name, id, or path prefix like 'parent / child')"),
        ] = None,
    ) -> dict[str, Any]:
        """Apps grouped by CapRover project, with per-project summary, dependencies between apps
        (from srv-captain--<app> references in env vars) and findings: stopped apps, missing
        HTTPS, env vars calling another app via its public domain, links to apps that don't exist."""
        return await _run(svc.list_projects(project))

    @mcp.tool(annotations=READ)
    async def caprover_get_app_config(
        app_name: AppName,
        reveal_secrets: Annotated[
            bool,
            Field(description="Show env var values. Requires CAPROVER_ALLOW_SECRET_REVEAL=true."),
        ] = False,
    ) -> dict[str, Any]:
        """Read an app's config: env vars (values masked), ports, volumes, domains, HTTP port,
        instances, deployed image and versions."""
        return await _run(svc.get_app_config(app_name, reveal_secrets))

    @mcp.tool(annotations=READ)
    async def caprover_get_app_status(app_name: AppName) -> dict[str, Any]:
        """Runtime state of an app: running/desired instances, task states, latest failure."""
        return await _run(svc.get_app_status(app_name))

    @mcp.tool(annotations=READ)
    async def caprover_get_app_logs(
        app_name: AppName,
        lines: Annotated[int, Field(ge=1, le=500, description="Last N lines (max 500)")] = 200,
        contains: Annotated[
            str | None,
            Field(description="Only lines containing this text (case-insensitive)"),
        ] = None,
    ) -> dict[str, Any]:
        """Runtime logs (stdout/stderr) of an app's containers. Env var values are redacted."""
        return await _run(svc.get_app_logs(app_name, lines, contains))

    @mcp.tool(annotations=READ)
    async def caprover_get_build_logs(
        app_name: AppName,
        lines: Annotated[int, Field(ge=1, le=2000, description="Last N lines")] = 200,
    ) -> dict[str, Any]:
        """Logs of the app's latest build/deploy and whether it is building or failed."""
        return await _run(svc.get_build_logs(app_name, lines))

    @mcp.tool(annotations=PLAN)
    async def caprover_plan_config_change(
        app_name: AppName,
        set_env: Annotated[
            dict[str, str] | None,
            Field(description='Env vars to add or update, e.g. {"LOG_LEVEL": "debug"}'),
        ] = None,
        unset_env: Annotated[list[str] | None, Field(description="Env var names to remove")] = None,
        instance_count: Annotated[
            int | None, Field(ge=0, description="Number of containers; 0 stops the app")
        ] = None,
        container_http_port: Annotated[
            int | None,
            Field(ge=1, le=65534, description="Port the container listens on"),
        ] = None,
        not_expose_as_web_app: Annotated[
            bool | None, Field(description="true = internal only, no public domain")
        ] = None,
        force_ssl: Annotated[bool | None, Field(description="Redirect HTTP to HTTPS")] = None,
        websocket_support: Annotated[bool | None, Field(description="Enable websockets")] = None,
        description: Annotated[str | None, Field(description="App description")] = None,
        ports: Annotated[
            list[dict[str, int]] | None,
            Field(
                description='Replace ALL host port mappings: [{"hostPort": 8081, '
                '"containerPort": 8080}]. [] removes all. Omit to keep current ones.'
            ),
        ] = None,
    ) -> dict[str, Any]:
        """Validate a config change and return a plan (diff + warnings + plan_id). Changes nothing.
        Only the given fields change; everything else in the app config is kept as is."""
        request = ChangeRequest(
            set_env=set_env,
            unset_env=unset_env,
            instance_count=instance_count,
            container_http_port=container_http_port,
            not_expose_as_web_app=not_expose_as_web_app,
            force_ssl=force_ssl,
            websocket_support=websocket_support,
            description=description,
            ports=ports,
        )
        return await _run(svc.plan_change(app_name, request))

    @mcp.tool(annotations=PLAN)
    async def caprover_list_config_backups(app_name: AppName) -> dict[str, Any]:
        """List config backups this MCP took before each change, newest first."""
        return await _run(svc.list_backups(app_name))

    @mcp.tool(annotations=PLAN)
    async def caprover_plan_restore_backup(
        app_name: AppName,
        backup_id: Annotated[str, Field(description="Id from caprover_list_config_backups")],
    ) -> dict[str, Any]:
        """Plan restoring an app's config from a backup. Changes nothing until applied."""
        return await _run(svc.plan_restore(app_name, backup_id))

    @mcp.tool(annotations=WRITE)
    async def caprover_apply_config_change(
        plan_id: Annotated[str, Field(description="plan_id returned by a plan tool")],
        ctx: Context,
    ) -> dict[str, Any]:
        """Apply a plan the user has confirmed. Backs up, applies, verifies the stored config and
        app health, and rolls back automatically on failure. A plan can be applied once."""
        return await _run(svc.apply_plan(plan_id, actor=_actor(settings, ctx)))

    @mcp.custom_route("/health", methods=["GET"])
    async def health(_: Request) -> JSONResponse:
        return JSONResponse({"status": "ok", "version": __version__})

    return mcp


class BearerAuthMiddleware:
    """Reject HTTP requests without `Authorization: Bearer <token>` of a configured user."""

    def __init__(
        self,
        app: Any,
        settings: Settings,
        open_paths: frozenset[str] = frozenset({"/health"}),
    ):
        self.app = app
        self.settings = settings
        self.open_paths = open_paths

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope.get("path") in self.open_paths:
            await self.app(scope, receive, send)
            return
        header = dict(scope.get("headers") or []).get(b"authorization", b"")
        if self.settings.user_for_bearer(header.decode("latin-1")):
            await self.app(scope, receive, send)
            return
        body = json.dumps({"error": "unauthorized"}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"www-authenticate", b'Bearer realm="caprover-mcp"'),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


def build_http_app(server: MCPServer, settings: Settings) -> Any:
    security = (
        TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=list(settings.allowed_hosts),
            allowed_origins=[f"https://{h}" for h in settings.allowed_hosts],
        )
        if settings.allowed_hosts
        else TransportSecuritySettings(enable_dns_rebinding_protection=False)
    )
    app = server.streamable_http_app(
        streamable_http_path="/mcp", transport_security=security, host=settings.host
    )
    if not settings.mcp_tokens:  # Settings.from_env enforces this for http
        raise ConfigError("No MCP auth token configured")
    return BearerAuthMiddleware(app, settings)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        settings = Settings.from_env()
    except ConfigError as exc:
        print(f"caprover-mcp: configuration error: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc

    server = create_server(settings)
    if settings.transport == "stdio":
        server.run("stdio")
        return

    import uvicorn

    logger.info("Serving MCP on http://%s:%s/mcp", settings.host, settings.port)
    uvicorn.run(
        build_http_app(server, settings),
        host=settings.host,
        port=settings.port,
        proxy_headers=True,
        forwarded_allow_ips="*",
        log_level="info",
    )
