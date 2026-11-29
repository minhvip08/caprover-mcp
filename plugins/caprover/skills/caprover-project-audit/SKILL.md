---
name: caprover-project-audit
description: Review CapRover apps grouped by project - what runs, how apps depend on each other, and config risks (missing dependency apps, services calling each other through public domains, apps without HTTPS, exposed databases, stopped apps) - and produce a prioritized report. Triggers - "phân tích project", "kiểm tra caprover", "audit", "rà soát app theo project", "project X có vấn đề gì", "health check all apps", "list services by project".
---

# Audit CapRover projects

## Steps

1. `caprover_list_projects` (all projects, or `project` = name / id / path such as `parent / child`).
   Each project has `summary` (apps, running, stopped, public, internal, persistent, errors,
   warnings), `apps` (state, exposure, https, image, `dependsOn`, `crossProjectDependencies`) and
   `findings` (`error` / `warning` / `info`). Apps without a project are under `(no project)`.
2. For apps with errors or that look down, check `caprover_get_app_status` and a short
   `caprover_get_app_logs` (`contains: "error"`) before concluding.
3. Write the report.

## Report format

Per project (skip empty ones), in the user's language:

- one line: N apps, running/stopped, public/internal;
- a dependency sketch when there are links, e.g. `web → api → db`, marking cross-project links and
  links to apps that do not exist;
- issues ordered by priority:
  1. **Errors**: env points to `srv-captain--x` but app `x` does not exist; running apps with failed
     tasks.
  2. **Security**: database exposed as a web app or with a published host port; public app without
     HTTPS.
  3. **Correctness**: service-to-service calls through public domains; HTTPS on but not forced.
  4. **Info**: stopped apps (often intended for dev), persistent data without volumes.

For each issue give the app, the env key or setting involved (never its value), why it matters
and the fix, marking which fixes the MCP can apply (env vars, `force_ssl`, `not_expose_as_web_app`,
ports, instances) and which need the dashboard (enable HTTPS, domains, volumes, deploys).

Finish with the top 3 actions. Offer to apply the MCP-fixable ones one app at a time through the
`caprover-update-config` skill (plan → confirm → apply); never batch-apply audit fixes.

## Judgement

- Stopped `-dev` apps are usually intentional; mention them, do not push to start them.
- A finding about a missing dependency inside a stopped app is lower priority than one in a
  running app.
- Exposing a DB host port can be intentional (admin access); flag it and ask rather than remove it.
