# caprover-mcp

Python 3.14 MCP server (`mcp` 2.x `MCPServer`) for one CapRover instance. See README.md for usage.

## Layout

- `caprover_mcp/config.py`: all env vars, validated at startup (fail fast).
- `caprover_mcp/client.py`: CapRover API v2 client: login, token cache, one re-login on 1102/1106.
- `caprover_mcp/changes.py`: pure validation/diff of config changes; the set of editable fields.
- `caprover_mcp/service.py`: plan → apply → verify → rollback orchestration, health checks.
- `caprover_mcp/analysis.py`: per-project grouping and findings.
- `caprover_mcp/server.py`: MCP tools, HTTP transport, bearer auth middleware.
- `tests/fake_caprover.py`: in-memory CapRover modelled on caprover/caprover source. Keep it faithful.
- `plugins/caprover/`: Claude Code + Codex plugin (remote MCP config + skills). Marketplaces:
  `.claude-plugin/marketplace.json` (Claude), `.agents/plugins/marketplace.json` (Codex).
  Claude reads `.mcp.json` (`${user_config.*}`), Codex reads `codex.mcp.json` (`bearer_token_env_var`).
  Bump `version` in both plugin manifests together. `tests/test_plugin.py` fails if a skill names a
  tool that does not exist; rename tools in skills when renaming them in `server.py`.
  Check with `claude plugin validate plugins/caprover` and `claude plugin validate .`.

## Rules

- `POST /appDefinitions/update` resets omitted fields. Always send the full current definition with
  only the requested edits; never build a partial body.
- Never return or log secrets: env values are masked (`changes.mask`), logs are redacted, the
  CapRover token and App Token never leave the client. Tests assert this; keep them.
- A new editable field needs: validation in `changes.build_plan`, a comparison in
  `comparable_view`, and tests for both the happy path and the rollback path.
- Write tools must stay two-step (plan, then apply with plan_id) and backup before writing.

## Commands

`make install`, `make test`, `make lint`, `make format`, `make ci` (what CI runs).

## Deploy

Push to `main` → `.github/workflows/deploy.yml` → GitHub environment `caprover` (secrets
`CAPROVER_SERVER`, `CAPROVER_APP_NAME`, `CAPROVER_APP_TOKEN`) → CapRover app. Container port 8000,
persistent dir `/data`. Runtime env vars are set in CapRover App Configs; never commit `.env`.

## Commits

`type(scope): message`, e.g. `feat(tools): add build log tool`, `fix(client): retry login once`.
