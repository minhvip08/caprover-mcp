---
name: caprover-read-config
description: Read CapRover settings through the caprover MCP tools. Use when the user asks what apps exist, which image/version an app runs, its env vars, ports, volumes, domains, HTTPS, instance count, container HTTP port or project; or to compare two apps' config. Triggers - "app X đang chạy image nào", "xem config/setting/env của app", "liệt kê app", "app nào thuộc project", "show caprover apps", "what env does X have".
---

# Read CapRover config

Answer questions about how apps are configured on the CapRover server, using the `caprover` MCP
server. Never guess a value that a tool can return.

## Tools

| Question | Tool |
|---|---|
| Is the MCP connected, which server? | `caprover_auth_status` |
| Which apps exist, what runs where | `caprover_list_apps` |
| Apps by project, links between apps | `caprover_list_projects` (optional `project`) |
| Full config of one app | `caprover_get_app_config` (`app_name`) |
| Is it running right now | `caprover_get_app_status` (`app_name`) |

## Steps

1. If the app name is unclear, call `caprover_list_apps` and match the user's words (dev apps end
   in `-dev`). Ask only if several apps match equally.
2. Call the narrowest tool. For one app, `caprover_get_app_config` returns: `envVars` (values
   masked as `<hidden: N chars>`), `ports`, `volumes`, `containerHttpPort`, `instanceCount`,
   `notExposeAsWebApp`, `forceSsl`, `customDomains`, `currentImage`, `recentVersions`,
   `appDeployTokenEnabled`.
3. Answer with what was asked, in the user's language. Use a short table for several fields or
   apps. Quote app and env var names exactly.

## Reading the fields

- Default domain of a public app: `https://<app>.<rootDomain>` (rootDomain from `caprover_list_apps`).
- `notExposeAsWebApp: true` means internal only; other apps reach it at
  `http://srv-captain--<app>:<port>`.
- `containerHttpPort` must be the port the container listens on; otherwise the domain returns 502.
- `instanceCount: 0` means the app is stopped.
- `currentImage` plus `recentVersions` shows what is deployed and what can be rolled back to in the
  dashboard (Deployment tab).
- `readOnlyAdvanced` (custom nginx, service override, pre-deploy script) can be read but not
  changed through the MCP.

## Secrets

- Env values stay masked. Do not ask for `reveal_secrets` unless the user explicitly needs a value;
  it only works when the server sets `CAPROVER_ALLOW_SECRET_REVEAL=true`. If a value is revealed,
  show only what was asked, never paste whole env lists with values.
- To check a value without revealing it (e.g. "is DATABASE_URL pointing at the right DB?"), use
  `caprover_list_projects`: its findings and `dependsOn` are computed from real values.

## Comparing apps (e.g. dev vs prod)

Call `caprover_get_app_config` for both and report differences: env keys present in one only, env
values whose length differs (a hint that values differ), image, port, instances, exposure, HTTPS.
Say clearly that masked values cannot be compared exactly.

## Limits

The MCP cannot create or delete apps, deploy images, manage domains/SSL, volumes or nginx config.
Point the user to the CapRover dashboard for those.
