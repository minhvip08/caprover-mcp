---
name: caprover-setup
description: Set up or authenticate the CapRover plugin - MCP URL and token, 401/502 from the MCP, caprover tools missing. Triggers - "authen caprover", "nhập token caprover", "cài caprover mcp", "caprover mcp 401".
---

# Set up the CapRover plugin

The user needs the MCP URL (`https://<domain>/mcp`) and their token (the part after `name:` in
the server's `MCP_AUTH_TOKENS`) from the server admin. Never ask for the token in chat; if it is
pasted, tell them to get a new one.

1. Install: `/plugin marketplace add minhvip08/caprover-mcp`, then `/plugin install caprover@caprover-mcp`.
   It asks for the URL and token. Where `/plugin` is unavailable (VS Code, JetBrains, desktop),
   run the same commands as `claude plugin marketplace add ...` / `claude plugin install ...`.
2. Set values from a terminal (token input hidden; zsh):
   `read -s "T?Token: "; echo; printf '{"mcp_url":"%s","mcp_token":"%s"}' 'https://<domain>/mcp' "$T" | claude plugin configure caprover@caprover-mcp --values-stdin; unset T`
3. Check with `claude plugin configure caprover@caprover-mcp` (both `set`), restart Claude Code or
   reload the window, then call `caprover_auth_status`.

Errors: 502 → the MCP app is down or its Container HTTP Port is not `8000`. 401 → wrong token.
No tools → restart. Full guide: `plugins/caprover/README.md` in github.com/minhvip08/caprover-mcp.
