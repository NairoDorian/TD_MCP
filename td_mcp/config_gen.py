"""Per-client MCP config + skill generation (Embody / twozero / multi-client).

Generates exact client configs (``.mcp.json``, ``claude_desktop_config.json``,
Codex TOML, Antigravity, OpenCode) plus a concise ``CLAUDE.md`` / ``AGENTS.md``
so users can wire both ``td-mcp-offline`` and ``td-mcp-live`` without
hand-editing config files.
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def generate_mcp_json(project_dir: str = PROJECT, include_offline: bool = True,
                      include_live: bool = True,
                      auth_token: Optional[str] = None,
                      tool_profile: Optional[str] = None) -> Dict[str, Any]:
    """Build the mcpServers block for stdio MCP clients."""
    servers: Dict[str, Any] = {}
    if include_offline:
        offline: Dict[str, Any] = {
            "command": "uv",
            "args": ["run", "--project", project_dir, "td-mcp-offline", "--mcp"],
        }
        if tool_profile:
            offline["env"] = {"TD_MCP_TOOL_PROFILE": tool_profile}
        servers["td-mcp-offline"] = offline
    if include_live:
        live: Dict[str, Any] = {
            "command": "uv",
            "args": ["run", "--project", project_dir, "td-mcp-live", "--mcp"],
        }
        env: Dict[str, str] = {}
        if auth_token:
            env["TD_MCP_AUTH_TOKEN"] = auth_token
        if tool_profile:
            env["TD_MCP_TOOL_PROFILE"] = tool_profile
        if env:
            live["env"] = env
        servers["td-mcp-live"] = live
    return {"mcpServers": servers}


def generate_codex_toml(project_dir: str = PROJECT,
                        auth_token: Optional[str] = None,
                        tool_profile: Optional[str] = None) -> str:
    """Generate a Codex ``config.toml`` snippet for both TD_MCP servers."""
    proj = project_dir.replace("\\", "/")
    lines = [
        "[mcp_servers.td-mcp-offline]",
        'command = "uv"',
        f'args = ["run", "--project", "{proj}", "td-mcp-offline", "--mcp"]',
    ]
    if tool_profile:
        lines.append(f'env = {{ TD_MCP_TOOL_PROFILE = "{tool_profile}" }}')
    lines += [
        "",
        "[mcp_servers.td-mcp-live]",
        'command = "uv"',
        f'args = ["run", "--project", "{proj}", "td-mcp-live", "--mcp"]',
    ]
    env_pairs = []
    if auth_token:
        env_pairs.append(f'TD_MCP_AUTH_TOKEN = "{auth_token}"')
    if tool_profile:
        env_pairs.append(f'TD_MCP_TOOL_PROFILE = "{tool_profile}"')
    if env_pairs:
        lines.append("env = { " + ", ".join(env_pairs) + " }")
    return "\n".join(lines) + "\n"


def generate_client_docs(client: str = "claude",
                         tools: Optional[List[str]] = None) -> str:
    """Generate a short AGENTS/CLAUDE skill doc for the chosen client."""
    tools = tools or [
        "td_docs_search", "td_docs_operator", "td_docs_parameter",
        "td_build_network", "create_node", "set_parameters",
        "connect_nodes", "build_and_verify", "scan_network",
        "search_network", "get_dependencies", "capture_viewport",
        "capture_grid", "observe", "read_textport", "edit_custom_parameters",
        "reinit_extensions", "health", "undo",
    ]
    lines = [
        f"# td-mcp for {client}",
        "",
        "Local-first TouchDesigner MCP: an offline doc/RAG server plus a live",
        "bridge client. Query docs offline; control a running TD over the bridge.",
        "",
        "## Tools",
    ]
    for t in tools:
        lines.append(f"- `{t}`")
    lines += [
        "",
        "## Rules",
        "- Prefer `td_docs_*` / `describe_op_type` before guessing parameter names.",
        "- Use `build_and_verify` or `build_network` -> `get_errors(recurse=true)` -> `health` -> `capture_viewport` / `capture_grid`.",
        "- Use `get_dependencies` before renaming or deleting operators; use `wire_insert` to splice into wires.",
        "- Wrap batches in `batch` and rely on the bridge's undo (`undo` / Ctrl+Z).",
        "- Respect risk tiers: `delete_node`, `execute_python`, `set_dat_text`, `dismiss_dialog`, and `undo(action='undo'|'redo')` are DESTRUCTIVE.",
    ]
    return "\n".join(lines)


def generate_skill(client: str = "claude",
                   project_dir: str = PROJECT,
                   auth_token: Optional[str] = None,
                   tool_profile: Optional[str] = None) -> Dict[str, str]:
    """Return a bundle of generated config artifacts (string contents)."""
    bundle = {
        "mcp.json": json.dumps(
            generate_mcp_json(project_dir=project_dir, auth_token=auth_token,
                              tool_profile=tool_profile),
            indent=2,
        ),
        "CLAUDE.md": generate_client_docs(client),
    }
    if client == "codex":
        bundle["config.toml"] = generate_codex_toml(
            project_dir=project_dir, auth_token=auth_token, tool_profile=tool_profile)
    return bundle


def write_configs(target_dir: str, project_dir: str = PROJECT,
                  client: str = "claude", auth_token: Optional[str] = None,
                  tool_profile: Optional[str] = None) -> Dict[str, str]:
    """Write the generated artifacts to ``target_dir``. Returns the file paths."""
    os.makedirs(target_dir, exist_ok=True)
    bundle = generate_skill(client, project_dir=project_dir,
                            auth_token=auth_token, tool_profile=tool_profile)
    paths: Dict[str, str] = {}
    mp = os.path.join(target_dir, ".mcp.json")
    with open(mp, "w", encoding="utf-8") as f:
        f.write(bundle["mcp.json"])
    paths["mcp"] = mp
    doc_name = "AGENTS.md" if client in ("codex", "antigravity", "opencode") else "CLAUDE.md"
    cd = os.path.join(target_dir, doc_name)
    with open(cd, "w", encoding="utf-8") as f:
        f.write(bundle["CLAUDE.md"])
    paths["docs"] = cd
    if client == "claude-desktop":
        cfg = os.path.join(target_dir, "claude_desktop_config.json")
        with open(cfg, "w", encoding="utf-8") as f:
            f.write(bundle["mcp.json"])
        paths["desktop_config"] = cfg
    elif client == "codex":
        toml_path = os.path.join(target_dir, "config.toml")
        with open(toml_path, "w", encoding="utf-8") as f:
            f.write(bundle["config.toml"])
        paths["codex_toml"] = toml_path
    elif client in ("antigravity", "opencode"):
        cfg_name = "mcp_config.json" if client == "antigravity" else "opencode.json"
        cfg = os.path.join(target_dir, cfg_name)
        with open(cfg, "w", encoding="utf-8") as f:
            if client == "opencode":
                json.dump({"$schema": "https://opencode.ai/config.json", **json.loads(bundle["mcp.json"])}, f, indent=2)
            else:
                f.write(bundle["mcp.json"])
        paths[f"{client}_config"] = cfg
    return paths


def main(argv: Optional[List[str]] = None) -> int:
    """CLI entry point: generate configs into the current directory."""
    import argparse

    ap = argparse.ArgumentParser(description="Generate td-mcp client configs + skill.")
    ap.add_argument("--target", default=os.getcwd(), help="output directory (default: cwd)")
    ap.add_argument("--client", default="claude",
                    choices=["claude", "claude-desktop", "cursor", "codex", "antigravity", "opencode"],
                    help="which client config to emit")
    ap.add_argument("--project", default=PROJECT, help="path to the td-mcp repo")
    ap.add_argument("--auth-token", default=None, help="TD_MCP_AUTH_TOKEN to embed")
    ap.add_argument("--profile", default=None, choices=["core", "build", "full"],
                    help="TD_MCP_TOOL_PROFILE to set in client config")
    args = ap.parse_args(argv)

    paths = write_configs(args.target, project_dir=args.project,
                          client=args.client, auth_token=args.auth_token,
                          tool_profile=args.profile)
    for kind, path in paths.items():
        print(f"[config_gen] wrote {kind}: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
