# CapRover plugin for Claude Code and Codex

Connects your agent to a deployed [CapRover MCP server](../../README.md) and adds skills that use it correctly:

| Skill | Use it for |
|---|---|
| `caprover-read-config` | Apps, images, env (masked), ports, domains, projects; compare apps |
| `caprover-read-logs` | Runtime and build logs, filtering, error summaries |
| `caprover-update-config` | Env vars, instances, HTTP port, HTTPS, port mappings: plan → confirm → apply |
| `caprover-rollback` | Restore a config backup |
| `caprover-troubleshoot` | 502s, crash loops, failed deploys, unreachable dependencies |
| `caprover-project-audit` | Per-project report of dependencies and config risks |

You need the MCP server's URL (`https://<your-mcp-app>/mcp`) and a personal token from its `MCP_AUTH_TOKENS`.

## Claude Code

```text
/plugin marketplace add minhvip08/caprover-mcp
/plugin install caprover@caprover-mcp
```

When the plugin is enabled, Claude Code asks for the MCP URL and your token. The token goes to secure storage, not to `settings.json`. To change the values later, run `claude plugin configure caprover@caprover-mcp`.

## Codex

Codex plugins cannot ask for a URL at install time. Fork this repo and set your URL in [`codex.mcp.json`](codex.mcp.json), then:

```bash
codex plugin marketplace add <you>/caprover-mcp
codex plugin add caprover@caprover-mcp
export CAPROVER_MCP_TOKEN=<your token>   # add to your shell profile
```

## Usage

Ask in plain language:
- "Which image and port does my-api run?"
- "Show the errors in my-api's logs from the last hour."
- "Set LOG_LEVEL=debug on worker."
- "Audit project shop."

Changes are always shown before they are applied and need your confirmation. If the app does not come back healthy, the MCP rolls the change back.
