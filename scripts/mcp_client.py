#!/usr/bin/env python3
"""Minimal MCP client for testing this server the way an MCP client (Claude, Codex...) uses it.

    # stdio: spawns `python -m caprover_mcp` with the current environment (CAPROVER_URL, ...)
    scripts/mcp_client.py tools
    scripts/mcp_client.py call caprover_list_apps
    scripts/mcp_client.py call caprover_get_app_logs '{"app_name": "web", "lines": 20}'

    # several calls in one session; "{plan_id}" is replaced by the last returned plan_id
    scripts/mcp_client.py call caprover_plan_config_change '{"app_name": "web", "set_env": {"A": "1"}}' \
                          call caprover_apply_config_change '{"plan_id": "{plan_id}"}'

    # streamable HTTP with bearer token (MCP_AUTH_TOKEN from the environment)
    scripts/mcp_client.py --http https://caprover-mcp.example.com/mcp call caprover_auth_status
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from contextlib import AsyncExitStack

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client


def parse_steps(items: list[str]) -> list[tuple[str, dict]]:
    steps, i = [], 0
    while i < len(items):
        if items[i] != "call" or i + 1 >= len(items):
            raise SystemExit(f"expected: call <tool> [json-args], got {items[i:]}")
        tool = items[i + 1]
        args = "{}"
        if i + 2 < len(items) and items[i + 2] != "call":
            args = items[i + 2]
            i += 1
        steps.append((tool, args))
        i += 2
    return steps


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--http", help="MCP URL, e.g. https://host/mcp (uses $MCP_AUTH_TOKEN)")
    parser.add_argument("command", choices=["tools", "call"])
    parser.add_argument("rest", nargs=argparse.REMAINDER)
    opts = parser.parse_args()

    async with AsyncExitStack() as stack:
        if opts.http:
            token = os.environ.get("MCP_AUTH_TOKEN", "")
            http = create_mcp_http_client(headers={"Authorization": f"Bearer {token}"})
            await stack.enter_async_context(http)
            read, write = await stack.enter_async_context(
                streamable_http_client(opts.http, http_client=http)
            )
        else:
            params = StdioServerParameters(
                command=sys.executable,
                args=["-m", "caprover_mcp"],
                env={**os.environ, "MCP_TRANSPORT": "stdio"},
            )
            read, write = await stack.enter_async_context(stdio_client(params))
        session = await stack.enter_async_context(ClientSession(read, write))
        await session.initialize()

        if opts.command == "tools":
            for tool in (await session.list_tools()).tools:
                print(f"{tool.name}: {(tool.description or '').splitlines()[0]}")
            return 0

        variables: dict[str, str] = {}
        failed = False
        for tool, raw_args in parse_steps(["call", *opts.rest]):
            for name, value in variables.items():
                raw_args = raw_args.replace("{" + name + "}", value)
            result = await session.call_tool(tool, json.loads(raw_args))
            payload = result.structured_content
            if payload is None:
                payload = [getattr(c, "text", str(c)) for c in result.content]
            print(f"=== {tool} {'ERROR' if result.is_error else 'ok'}")
            print(json.dumps(payload, indent=2, ensure_ascii=False))
            failed |= bool(result.is_error)
            if isinstance(payload, dict) and isinstance(payload.get("plan_id"), str):
                variables["plan_id"] = payload["plan_id"]
            if isinstance(payload, dict) and isinstance(payload.get("backup_id"), str):
                variables["backup_id"] = payload["backup_id"]
        return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
