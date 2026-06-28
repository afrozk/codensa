#!/usr/bin/env python3
"""
integrate.py — One-command setup for AI coding tools.

Writes the MCP server config into:
  - Claude Code   → .claude/mcp.json  (or updates .claude/settings.json)
  - Cursor        → .cursor/mcp.json
  - Codex/OpenAI  → prints env var + instructions

Usage:
  python integrate.py [TARGET_PROJECT_DIR] [--tool claude|cursor|codex|all]
"""

import json
import os
import sys
import shutil
from pathlib import Path

THIS_DIR = Path(__file__).parent.resolve()


def find_server_executable() -> str:
    """Find the right way to invoke server.py."""
    # If installed as package
    if shutil.which("codensa"):
        return "codensa"
    # Fall back to python path
    python = sys.executable
    server = str(THIS_DIR / "server.py")
    return f"{python} {server}"


def mcp_config(project_root: str) -> dict:
    """Build the MCP server config block."""
    exe = find_server_executable()
    if exe == "codensa":
        cmd = ["codensa", "serve", project_root]
    else:
        cmd = [sys.executable, str(THIS_DIR / "server.py"), project_root]
    return {
        "mcpServers": {
            "codensa": {
                "command": cmd[0],
                "args": cmd[1:],
                "env": {
                    "PROJECT_ROOT": project_root
                }
            }
        }
    }


def integrate_claude_code(project_root: str):
    """Write .claude/mcp.json for Claude Code."""
    claude_dir = Path(project_root) / ".claude"
    claude_dir.mkdir(exist_ok=True)
    cfg_path = claude_dir / "mcp.json"

    existing = {}
    if cfg_path.exists():
        try:
            existing = json.loads(cfg_path.read_text())
        except Exception:
            pass

    config = mcp_config(project_root)
    existing.setdefault("mcpServers", {})
    existing["mcpServers"]["codensa"] = config["mcpServers"]["codensa"]

    cfg_path.write_text(json.dumps(existing, indent=2))
    print(f"✅ Claude Code: wrote {cfg_path}")
    print(f"   Restart Claude Code and it will auto-index on first prompt.\n")


def integrate_cursor(project_root: str):
    """Write .cursor/mcp.json for Cursor."""
    cursor_dir = Path(project_root) / ".cursor"
    cursor_dir.mkdir(exist_ok=True)
    cfg_path = cursor_dir / "mcp.json"

    existing = {}
    if cfg_path.exists():
        try:
            existing = json.loads(cfg_path.read_text())
        except Exception:
            pass

    config = mcp_config(project_root)
    existing.setdefault("mcpServers", {})
    existing["mcpServers"]["codensa"] = config["mcpServers"]["codensa"]

    cfg_path.write_text(json.dumps(existing, indent=2))
    print(f"✅ Cursor: wrote {cfg_path}")
    print(f"   Restart Cursor → Settings → MCP to verify the server appears.\n")


def integrate_codex(project_root: str):
    """Print instructions for OpenAI Codex / CLI."""
    config = mcp_config(project_root)
    server_block = config["mcpServers"]["codensa"]
    cmd_str = " ".join([server_block["command"]] + server_block["args"])
    print("📋 Codex / OpenAI CLI — add to your codex.yaml or run:")
    print(f"""
  export PROJECT_CONTEXT_CMD="{cmd_str}"
  # Or in codex.yaml:
  mcp_servers:
    codensa:
      command: {server_block['command']}
      args: {json.dumps(server_block['args'])}
      env:
        PROJECT_ROOT: {project_root}
""")


def print_system_prompt_snippet():
    print("""
── SUGGESTED SYSTEM PROMPT ADDITION ────────────────────────────────────────
You have access to the codensa MCP server. At the start of EVERY
session, call `project_summary` to load the project map. Use `semantic_search`
before reading any file. Use `find_symbol` to locate classes/functions.
Only call `get_file_content` when you need exact implementation details.
This saves tokens and reduces context switching.
────────────────────────────────────────────────────────────────────────────
""")


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Integrate codensa MCP with AI coding tools")
    parser.add_argument("project_root", nargs="?", default=os.getcwd(),
                        help="Target project directory (default: cwd)")
    parser.add_argument("--tool", default="all", choices=["claude", "cursor", "codex", "all"],
                        help="Which tool to configure (default: all)")
    parser.add_argument("--index", action="store_true",
                        help="Also run initial index now")
    args = parser.parse_args()

    root = str(Path(args.project_root).resolve())
    print(f"\n🔧 Integrating codensa for: {root}\n")

    if args.index:
        print("📊 Running initial index...")
        sys.path.insert(0, str(THIS_DIR))
        from src.indexer import CodensaIndexer
        idx = CodensaIndexer(root)
        meta = idx.index(force=False, verbose=True)
        print(f"   ✅ Indexed {meta.get('file_count')} files\n")

    if args.tool in ("claude", "all"):
        integrate_claude_code(root)
    if args.tool in ("cursor", "all"):
        integrate_cursor(root)
    if args.tool in ("codex", "all"):
        integrate_codex(root)

    print_system_prompt_snippet()


if __name__ == "__main__":
    main()
