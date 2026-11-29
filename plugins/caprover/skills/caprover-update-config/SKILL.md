---
name: caprover-update-config
description: Change a CapRover app's config safely through the caprover MCP - add/change/remove env vars, scale instances or stop an app, change the container HTTP port, toggle HTTPS redirect, websocket or internal-only, set host port mappings. Always plan, show the diff, get explicit confirmation, then apply. Triggers - "sửa env", "thêm biến môi trường", "đổi config", "scale app", "tắt app", "đổi port", "set env var", "update config", "bật force https".
---

# Update CapRover config safely

Every change goes through two tool calls. The MCP enforces this; follow it in the conversation too.

1. `caprover_plan_config_change` validates and returns `plan_id`, `changes`, `warnings`.
   Nothing is changed yet.
2. **Show the user the changes and warnings, then stop and wait for an explicit yes.**
3. `caprover_apply_config_change` with that `plan_id` backs up, applies, verifies the stored config
   and the app's health, and rolls back by itself if something fails.

Never call apply in the same turn as plan, never apply a plan the user has not confirmed, and never
reuse a confirmation for a different plan. A plan applies once and expires after 15 minutes.

## What can be changed (plan parameters)

| Parameter | Effect |
|---|---|
| `set_env` `{KEY: "value"}` | Add or update env vars. Other env vars are kept. Values must be strings. |
| `unset_env` `["KEY"]` | Remove env vars (must exist). |
| `instance_count` | Number of containers; `0` stops the app. Persistent-data apps: max 1. |
| `container_http_port` | Port nginx proxies to; must be the port the app listens on. |
| `force_ssl` | Redirect HTTP to HTTPS; needs HTTPS enabled on a domain first. |
| `not_expose_as_web_app` | `true` = internal only (no public domain). |
| `websocket_support` | Enable websockets. |
| `description` | App description. |
| `ports` | Replaces **all** host port mappings, `[{"hostPort": 8081, "containerPort": 8080}]`; `[]` removes all. Omit to keep them. |

Anything else (image/deploy, volumes, domains, SSL certificates, nginx config, App Token, creating
or deleting apps) is not possible through the MCP: send the user to the dashboard.

## Before planning

- Read the current config with `caprover_get_app_config` so the request is right (exact env key
  names, current port, persistent data).
- Secret values: use exactly what the user gave. Do not invent values, do not echo secrets back in
  your messages; refer to them by key name.
- Env vars read at **build** time (`VITE_*`, `NEXT_PUBLIC_*`, `REACT_APP_*`) are baked into the
  image: changing them in CapRover has no effect until the app is rebuilt and redeployed (often via
  CI). Tell the user before planning such a change.
- Calls between apps use `http://srv-captain--<app>:<port>`, never another app's public domain.
- If the app is `protected` or the MCP is read-only, the plan is refused: tell the user, do not
  look for a workaround.

## Presenting the plan

Show, in the user's language:
- app name and each line of `changes` (values are masked, keep them masked);
- every `warning`, notably: the container restarts (single-instance apps are down for a few
  seconds), `instance_count=0` stops the app, a wrong HTTP port gives 502, internal-only removes
  the public domain;
- then ask: "Apply this change?" and wait.

## After applying

Report from the result:
- `applied` + `message`, and `health.detail` (what was checked: runtime tasks and/or HTTP probe);
- `backup_id` (needed to undo later);
- if `rolledBack: true`: the change was reverted. Explain `rollbackReason`, summarize `recentLogs`,
  and propose a fix. Do not retry the same change blindly.
- if `rollback.ok` is false: say it clearly as urgent; offer `caprover-rollback` with `backup_id`.
- if `health.checked` is false: config was verified but app health could not be (internal app
  without HTTP on old CapRover); suggest checking `caprover_get_app_logs`.

Errors such as "config changed since the plan" or "Unknown or expired plan_id" mean: re-read the
config, make a new plan, ask again.

## Several changes

Group edits to the same app into one plan (e.g. several env vars) so the app restarts once. For
several apps, plan and confirm each app separately, dependencies first (DB before API before web).
