"""Keep the Claude/Codex plugin in sync with the MCP server it drives."""

from __future__ import annotations

import json
import re
from pathlib import Path

from caprover_mcp.server import create_server

from .conftest import make_settings, run

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "caprover"


def skill_files() -> list[Path]:
    return sorted((PLUGIN / "skills").glob("*/SKILL.md"))


def test_skills_only_reference_existing_tools(tmp_path):
    tools = {t.name for t in run(create_server(make_settings(tmp_path)).list_tools())}
    for path in skill_files():
        mentioned = set(re.findall(r"\bcaprover_[a-z_]+\b", path.read_text()))
        assert mentioned <= tools, f"{path.parent.name} mentions unknown tools {mentioned - tools}"


def test_skill_front_matter_matches_directory():
    assert len(skill_files()) >= 6
    for path in skill_files():
        text = path.read_text()
        match = re.match(r"---\nname: ([a-z0-9-]+)\ndescription: (.+?)\n---\n", text, re.S)
        assert match, f"{path} has no front matter"
        assert match.group(1) == path.parent.name
        assert len(match.group(2)) <= 1024


def test_manifests_point_at_the_plugin():
    claude_market = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text())
    codex_market = json.loads((ROOT / ".agents/plugins/marketplace.json").read_text())
    assert claude_market["plugins"][0]["source"] == "./plugins/caprover"
    assert codex_market["plugins"][0]["source"]["path"] == "./plugins/caprover"

    claude = json.loads((PLUGIN / ".claude-plugin/plugin.json").read_text())
    codex = json.loads((PLUGIN / ".codex-plugin/plugin.json").read_text())
    assert claude["name"] == codex["name"] == "caprover"
    assert claude["version"] == codex["version"]
    assert claude["userConfig"]["mcp_token"]["sensitive"] is True

    claude_mcp = json.loads((PLUGIN / ".mcp.json").read_text())["mcpServers"]["caprover"]
    assert claude_mcp["headers"]["Authorization"] == "Bearer ${user_config.mcp_token}"
    codex_mcp = json.loads((PLUGIN / codex["mcpServers"]).read_text())["mcpServers"]["caprover"]
    assert codex_mcp["bearer_token_env_var"] == "CAPROVER_MCP_TOKEN"
    assert codex_mcp["url"].endswith("/mcp")
