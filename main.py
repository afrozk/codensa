#!/usr/bin/env python3
"""
codensa CLI

Usage:
  codensa index [PATH]          # Index project (auto on first run)
  codensa summary [PATH]        # Print project summary
  codensa search QUERY [PATH]   # Semantic search
  codensa status [PATH]         # Show index status
  codensa serve [PATH]          # Start MCP server (stdio)
  codensa serve --http [PATH]   # Start MCP server (HTTP)
"""

import sys
import os
import argparse
from pathlib import Path


def cmd_index(root: str, force: bool = False):
    from src.indexer import CodensaIndexer
    idx = CodensaIndexer(root)
    meta = idx.index(force=force, verbose=True)
    print(f"\n✅ Indexed {meta.get('file_count')} files into {meta.get('chunk_count')} chunks.")
    print(f"   Graph: {meta.get('node_count')} nodes, {meta.get('edge_count')} edges")
    print(f"   Summary: {root}/.codensa/summary.md")


def cmd_summary(root: str):
    from src.indexer import CodensaIndexer
    idx = CodensaIndexer(root)
    if not idx.is_indexed():
        print("Not indexed yet. Run: codensa index")
        sys.exit(1)
    idx.load()
    print(idx.get_summary())


def cmd_search(query: str, root: str, top_k: int = 5):
    from src.indexer import CodensaIndexer
    idx = CodensaIndexer(root)
    if not idx.is_indexed():
        print("Not indexed yet. Run: codensa index")
        sys.exit(1)
    idx.load()
    hits = idx.query(query, top_k=top_k)
    for i, hit in enumerate(hits, 1):
        print(f"\n[{i}] {hit['file']} (score: {hit['score']})")
        print("-" * 60)
        print(hit["text"][:500])


def cmd_status(root: str):
    from src.indexer import CodensaIndexer
    import time
    idx = CodensaIndexer(root)
    if not idx.is_indexed():
        print("❌ Not indexed. Run: codensa index")
        return
    idx.load()
    meta = idx.meta
    ts = meta.get("indexed_at", 0)
    stale = idx.needs_reindex()
    print(f"Root    : {meta.get('project_root')}")
    print(f"Indexed : {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ts))}")
    print(f"Files   : {meta.get('file_count')}")
    print(f"Chunks  : {meta.get('chunk_count')}")
    print(f"Nodes   : {meta.get('node_count')}")
    print(f"Stale   : {'YES ⚠️' if stale else 'No ✅'}")


def cmd_serve(root: str, transport: str = "stdio", port: int = 8765):
    os.environ["PROJECT_ROOT"] = root
    # Patch sys.argv so server.py doesn't re-parse
    sys.argv = ["server.py", root, f"--transport={transport}", f"--port={port}"]
    import importlib.util, types
    spec = importlib.util.spec_from_file_location(
        "server", Path(__file__).parent / "server.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)


def main():
    parser = argparse.ArgumentParser(
        prog="codensa",
        description="Codensa — GraphRAG-powered code context MCP server for AI coding assistants",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # index
    p_idx = sub.add_parser("index", help="Index the project")
    p_idx.add_argument("path", nargs="?", default=os.getcwd())
    p_idx.add_argument("--force", action="store_true", help="Force full reindex")

    # summary
    p_sum = sub.add_parser("summary", help="Print project summary")
    p_sum.add_argument("path", nargs="?", default=os.getcwd())

    # search
    p_srch = sub.add_parser("search", help="Semantic search")
    p_srch.add_argument("query")
    p_srch.add_argument("path", nargs="?", default=os.getcwd())
    p_srch.add_argument("--top", type=int, default=5)

    # status
    p_stat = sub.add_parser("status", help="Show index status")
    p_stat.add_argument("path", nargs="?", default=os.getcwd())

    # serve
    p_srv = sub.add_parser("serve", help="Start MCP server")
    p_srv.add_argument("path", nargs="?", default=os.getcwd())
    p_srv.add_argument("--http", action="store_true", help="Use HTTP transport")
    p_srv.add_argument("--port", type=int, default=8765)
    p_srv.add_argument("--reindex", action="store_true", help="Force reindex on start")

    args = parser.parse_args()

    if args.command == "index":
        cmd_index(args.path, force=args.force)
    elif args.command == "summary":
        cmd_summary(args.path)
    elif args.command == "search":
        cmd_search(args.query, args.path, top_k=args.top)
    elif args.command == "status":
        cmd_status(args.path)
    elif args.command == "serve":
        if args.reindex:
            from src.indexer import CodensaIndexer
            idx = CodensaIndexer(args.path)
            idx.index(force=True, verbose=True)
        transport = "streamable-http" if args.http else "stdio"
        cmd_serve(args.path, transport=transport, port=args.port)


if __name__ == "__main__":
    main()
