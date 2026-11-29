---
name: caprover-troubleshoot
description: Diagnose a broken CapRover app - site down, 502/503/504, crash loop, deploy stuck or failed, app cannot reach its database or another service - using status, logs and config from the caprover MCP, then propose a fix. Triggers - "app bị lỗi", "web không vào được", "502 bad gateway", "app crash", "deploy không lên", "api không gọi được db", "why is X down", "debug caprover app".
---

# Troubleshoot a CapRover app

Collect evidence first, then explain the cause and propose a fix. Do not change anything during
diagnosis; fixes go through the `caprover-update-config` skill (plan → confirm → apply).

## 1. Gather (read-only, in this order)

1. `caprover_get_app_status`: running vs desired instances, task states, exit codes,
   `latestFailure`, `taskHistory`. (On old CapRover `runtime` is null; rely on logs.)
2. `caprover_get_build_logs`: is it building, did the last build/pull fail, which image.
3. `caprover_get_app_logs` (200 lines; then `contains: "error"` etc.).
4. `caprover_get_app_config`: `containerHttpPort`, `instanceCount`, `notExposeAsWebApp`, env keys.
5. `caprover_list_projects` with the app's project: dependencies (`dependsOn`) and findings for
   the app and the apps it calls. Check dependencies' status/logs too when the error points there.

## 2. Match the symptom

| Evidence | Cause | Fix |
|---|---|---|
| Tasks running, no errors, domain 502 | `containerHttpPort` ≠ port the app listens on (look for "listening on :8000" in logs, `PORT` env, Dockerfile `EXPOSE`) | Set `container_http_port` |
| `instanceCount: 0` / no tasks | App stopped | `instance_count: 1` |
| Tasks failed, exit code ≠ 0, same error before each restart | Crash loop: config/env missing, bad value, migration error | Fix env per the error, or redeploy a good image |
| Error names `srv-captain--x` not found / refused | Dependency missing, stopped or wrong port | Fix the `<CALLEE>_URL` env, start the dependency |
| Env URL uses a public `*.rootDomain` domain for service-to-service calls | Should use `http://srv-captain--<app>:<port>` | Change that env var |
| Build log: unauthorized / denied / manifest unknown | Registry credentials or wrong image tag | Dashboard: Cluster → Docker Registry; check CI image tag |
| `isAppBuilding` stays true | Deploy in progress or stuck | Wait; if stuck, check build log; config changes are refused while building |
| Frontend calls wrong API URL after env change | Build-time var (`VITE_*`, `NEXT_PUBLIC_*`) | Rebuild/redeploy, not a CapRover env change |
| HTTPS errors, public app without HTTPS | HTTPS not enabled | Dashboard: Enable HTTPS, then `force_ssl: true` |

## 3. Report

In the user's language:
- **Cause**, with the evidence (one quoted log line, the status numbers, the config value);
- **Fix**: the exact change (e.g. `container_http_port: 8000`) or the dashboard/CI step;
- **Confidence** and what would confirm it if uncertain.

Then offer to apply the fix. If the user agrees, follow `caprover-update-config`: plan, show,
wait for yes, apply, and report health (the MCP rolls back on its own if the fix makes it worse).
