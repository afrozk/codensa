# Project Context — Claude Code Instructions

This project has a **codensa MCP server** attached.  
It has already indexed the entire codebase into a GraphRAG knowledge store.

## How to use it (saves tokens!)

| Step | Tool | When |
|------|------|------|
| 1 | `project_summary` | **Always call first** — gives you the full project map |
| 2 | `semantic_search` | Find relevant code by description before opening files |
| 3 | `find_symbol` | Locate a class/function definition |
| 4 | `file_graph` | See what imports/is-imported-by a file |
| 5 | `get_file_content` | Only when you need exact implementation |
| 6 | `hot_files` | Understand architecture from most-imported modules |
| 7 | `reindex` | After major refactors or adding new files |

## Token-saving rules

- **Never** start by listing directory contents or reading multiple files
- **Always** use `semantic_search` before `get_file_content`
- `project_summary` replaces reading 10–50 files on session start
- Use `find_symbol` instead of `grep` or file scanning
