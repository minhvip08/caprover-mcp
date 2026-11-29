# CapRover plugin for Claude Code and Codex

Connects your agent to a deployed [CapRover MCP server](../../README.md) and adds skills that use it correctly:

| Skill | Use it for |
|---|---|
| `caprover-setup` | Install, set the MCP URL and token, fix 401/502 and missing tools, add users |
| `caprover-read-config` | Apps, images, env (masked), ports, domains, projects; compare apps |
| `caprover-read-logs` | Runtime and build logs, filtering, error summaries |
| `caprover-update-config` | Env vars, instances, HTTP port, HTTPS, port mappings: plan → confirm → apply |
| `caprover-rollback` | Restore a config backup |
| `caprover-troubleshoot` | 502s, crash loops, failed deploys, unreachable dependencies |
| `caprover-project-audit` | Per-project report of dependencies and config risks |

## Before you start

Ask whoever runs the MCP server for two values:

| Value | Example |
|---|---|
| MCP URL | `https://caprover-mcp.example.com/mcp` (ends in `/mcp`) |
| Your token | the part **after** `name:` in your entry of `MCP_AUTH_TOKENS` |

Check that the server is up: `curl https://caprover-mcp.example.com/health` should print `{"status":"ok",...}`.

Keep the token out of chats, issues and commits. If it leaks, ask for a new one.

## Claude Code (terminal)

```text
/plugin marketplace add minhvip08/caprover-mcp
/plugin install caprover@caprover-mcp
```

Claude Code asks for the MCP URL and your token. The token goes to secure storage, not to `settings.json`. Restart Claude Code, then run `/mcp`: `caprover` should be connected.

To change the values later, run `/plugin configure caprover@caprover-mcp`.

## Claude Code in VS Code, JetBrains or the desktop app

`/plugin` is not available there. Install from a terminal with the `claude` CLI instead; the extension uses the same settings.

1. Add the marketplace and install the plugin:

   ```bash
   claude plugin marketplace add minhvip08/caprover-mcp
   claude plugin install caprover@caprover-mcp
   ```

   If adding the marketplace fails because you have no GitHub SSH key, use the HTTPS URL instead:
   `claude plugin marketplace add https://github.com/minhvip08/caprover-mcp.git`.

2. Set the URL and token. The token prompt does not echo what you type or paste:

   ```zsh
   read "URL?MCP URL: "; read -s "TOKEN?MCP token: "; echo
   python3 -c 'import json,sys; print(json.dumps({"mcp_url":sys.argv[1],"mcp_token":sys.argv[2]}))' "$URL" "$TOKEN" \
     | claude plugin configure caprover@caprover-mcp --values-stdin
   unset TOKEN
   ```

   In bash, replace the first line with `read -p "MCP URL: " URL; read -s -p "MCP token: " TOKEN; echo`.

3. Check that both values are saved. The output must show `set` for each:

   ```bash
   claude plugin configure caprover@caprover-mcp
   ```

   Running this command without `--values-stdin` only shows the values; it does not save anything.

4. Reload the editor (VS Code: <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>P</kbd> → **Developer: Reload Window**) so it loads the `caprover_*` tools.

## Check that it works

Ask Claude: "Check the CapRover MCP auth status." It should call `caprover_auth_status` and report that it is connected to CapRover.

| Symptom | Cause and fix |
|---|---|
| `/health` or `/mcp` returns **502** | The MCP app is down, or its **Container HTTP Port** in CapRover is not `8000`. Ask the server admin. |
| `/mcp` returns **401** | Wrong token. Use only the part after `name:`, then set it again (step 2). |
| `configure` still shows `not set` | The values were not piped with `--values-stdin`. Repeat step 2. |
| Claude has no `caprover_*` tools | Restart Claude Code or reload the editor after installing or configuring. |

## Update or remove

```bash
claude plugin marketplace update caprover-mcp
claude plugin update caprover@caprover-mcp     # restart Claude Code afterwards
claude plugin uninstall caprover@caprover-mcp
```

## Codex

Codex plugins cannot ask for a URL at install time. Fork this repo and set your URL in [`codex.mcp.json`](codex.mcp.json), then:

```bash
codex plugin marketplace add <you>/caprover-mcp
codex plugin add caprover@caprover-mcp
export CAPROVER_MCP_TOKEN=<your token>   # add to your shell profile
```

## Adding a user (server admin)

1. Generate a token: `openssl rand -hex 32`.
2. In CapRover, open the MCP app → **App Configs**, append `,<name>:<token>` to `MCP_AUTH_TOKENS`, then **Save & Restart**. Names and tokens must be unique, and each token must be at least 32 characters.
3. Send the person the MCP URL and their token over a private channel. Each change they apply is recorded under `<name>`.

To revoke access, remove the entry and restart the app.

## Usage

Ask in plain language:
- "Which image and port does my-api run?"
- "Show the errors in my-api's logs from the last hour."
- "Set LOG_LEVEL=debug on worker."
- "Audit project shop."

Changes are always shown before they are applied and need your confirmation. If the app does not come back healthy, the MCP rolls the change back.
