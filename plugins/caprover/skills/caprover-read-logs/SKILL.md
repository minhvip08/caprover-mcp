---
name: caprover-read-logs
description: Read CapRover app runtime logs and build/deploy logs through the caprover MCP tools, filter them, and summarize errors. Use when the user asks to see logs, find an error, check why a deploy failed or what an app printed. Triggers - "đọc log", "xem log app X", "log lỗi", "deploy fail", "build log", "tail logs", "grep logs for", "why did the build fail".
---

# Read CapRover logs

## Which log

| Need | Tool | Notes |
|---|---|---|
| What the running container prints (stdout/stderr) | `caprover_get_app_logs` | Last ≤ 500 lines of the service, timestamped, sorted by time across tasks |
| Why a deploy/build failed, which image was pulled | `caprover_get_build_logs` | Latest build only; `isBuildFailed` / `isAppBuilding` flags |
| Whether containers are up, crash history | `caprover_get_app_status` | Task states, exit codes, latest failure |

## Steps

1. Resolve the app name (`caprover_list_apps` if unsure).
2. Start small: `caprover_get_app_logs` with `lines` 100-200. Use `contains` to filter
   (case-insensitive substring), e.g. `error`, `exception`, `traceback`, `warn`, a request path,
   a user id. Widen `lines` (max 500) only if needed.
3. For deploy problems read `caprover_get_build_logs` first, then the runtime logs of the new
   container.
4. Summarize, do not dump. Report:
   - the first relevant error and its timestamp, quoted exactly (one or a few lines);
   - how often it repeats and whether it is still happening (compare with the newest timestamps);
   - the likely cause and the next step.
   Show raw lines only when the user asks for them.

## Reading the output

- Lines start with a Docker timestamp in UTC (`2026-11-29T07:17:42.27Z`). Convert to the user's
  time zone when it helps.
- `[REDACTED]` replaces the app's env var values; this is expected, do not try to recover them.
- Multi-line stack traces: the first line holds the timestamp, continuation lines follow it.
- An empty log usually means the app is stopped (`instanceCount: 0`) or never started; check
  `caprover_get_app_status`.
- Only the last 500 lines exist through the API. For older history say so; the user needs
  `docker service logs srv-captain--<app>` on the server.

## Common patterns

| Log shows | Usually means |
|---|---|
| `connection refused` / `could not translate host name "srv-captain--x"` | Dependency app `x` is down, misnamed or on another port (`caprover_list_projects` flags missing apps) |
| `server closed the connection unexpectedly` (Postgres) | DB restarted or connection dropped; check the DB app's status/logs |
| Nothing new, but the domain returns 502 | `containerHttpPort` does not match the port the app listens on |
| `Pulling this image ... unauthorized/denied` in build log | CapRover registry credentials cannot read the image |
| Repeated start lines, rising task history | Crash loop: look for the error just before each start |

For a full diagnosis use the `caprover-troubleshoot` skill.
