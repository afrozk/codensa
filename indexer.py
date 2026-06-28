"""
GraphRAG Indexer - Parses a codebase into a knowledge graph with embeddings.
On first run, scans all code files and builds:
  - AST-level symbol graph (functions, classes, imports, calls)
  - File dependency graph
  - Semantic embeddings stored in ChromaDB
  - Compressed project summary
"""

import os
import ast
import json
import hashlib
import re
import time
import pickle
from pathlib import Path
from typing import Optional
import networkx as nx
import tiktoken

# ── Constants ──────────────────────────────────────────────────────────────────

SUPPORTED_EXTENSIONS = {
    ".py", ".ts", ".tsx", ".js", ".jsx",
    ".go", ".java", ".cs", ".rb", ".rs",
    ".md", ".yaml", ".yml", ".json", ".toml", ".env.example"
}

IGNORE_DIRS = {
    "node_modules", ".git", "__pycache__", ".venv", "venv",
    "dist", "build", ".next", ".nuxt", "coverage", ".pytest_cache",
    ".mypy_cache", "htmlcov", ".tox", "eggs", "*.egg-info"
}

MAX_FILE_SIZE_KB = 200  # Skip files larger than this
TOKEN_BUDGET = 8000     # Max tokens for a single summary context

# ── Utilities ──────────────────────────────────────────────────────────────────

def file_hash(path: str) -> str:
    """SHA256 of file content for change detection."""
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()[:16]
    except Exception:
        return ""


def count_tokens(text: str) -> int:
    try:
        enc = tiktoken.get_encoding("cl100k_base")
        return len(enc.encode(text))
    except Exception:
        return len(text) // 4


def truncate_to_tokens(text: str, max_tokens: int) -> str:
    try:
        enc = tiktoken.get_encoding("cl100k_base")
        tokens = enc.encode(text)
        if len(tokens) <= max_tokens:
            return text
        return enc.decode(tokens[:max_tokens]) + "\n... [truncated]"
    except Exception:
        return text[:max_tokens * 4]


# ── Python AST Parser ──────────────────────────────────────────────────────────

class PythonASTParser:
    """Extracts symbols and relationships from Python files."""

    def parse(self, filepath: str, content: str) -> dict:
        symbols = []
        imports = []
        calls = []
        classes = []
        functions = []

        try:
            tree = ast.parse(content, filename=filepath)
        except SyntaxError:
            return {"symbols": [], "imports": [], "calls": [], "classes": [], "functions": []}

        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                functions.append({
                    "name": node.name,
                    "line": node.lineno,
                    "args": [a.arg for a in node.args.args],
                    "docstring": ast.get_docstring(node) or "",
                    "decorators": [ast.unparse(d) for d in node.decorator_list],
                })
                symbols.append(node.name)

            elif isinstance(node, ast.ClassDef):
                bases = []
                for b in node.bases:
                    try:
                        bases.append(ast.unparse(b))
                    except Exception:
                        pass
                classes.append({
                    "name": node.name,
                    "line": node.lineno,
                    "bases": bases,
                    "docstring": ast.get_docstring(node) or "",
                    "methods": [
                        n.name for n in ast.walk(node)
                        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
                    ],
                })
                symbols.append(node.name)

            elif isinstance(node, ast.Import):
                for alias in node.names:
                    imports.append(alias.name)

            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    imports.append(node.module)

            elif isinstance(node, ast.Call):
                try:
                    call_str = ast.unparse(node.func)
                    if len(call_str) < 60:
                        calls.append(call_str)
                except Exception:
                    pass

        return {
            "symbols": list(set(symbols)),
            "imports": list(set(imports)),
            "calls": list(set(calls[:50])),
            "classes": classes,
            "functions": functions,
        }


# ── Generic Parser (regex-based for other languages) ──────────────────────────

class GenericParser:
    """Regex-based symbol extractor for non-Python files."""

    PATTERNS = {
        ".ts": {
            "function": r"(?:export\s+)?(?:async\s+)?function\s+(\w+)",
            "class": r"(?:export\s+)?class\s+(\w+)",
            "import": r"(?:import|from)\s+['\"]([^'\"]+)['\"]",
            "interface": r"(?:export\s+)?interface\s+(\w+)",
        },
        ".js": {
            "function": r"(?:export\s+)?(?:async\s+)?function\s+(\w+)|const\s+(\w+)\s*=\s*(?:async\s+)?\(",
            "class": r"(?:export\s+)?class\s+(\w+)",
            "import": r"(?:import|require)\s*\(?['\"]([^'\"]+)['\"]",
        },
        ".go": {
            "function": r"func\s+(?:\(\w+\s+\*?\w+\)\s+)?(\w+)\s*\(",
            "import": r'"([^"]+)"',
            "struct": r"type\s+(\w+)\s+struct",
        },
    }

    def parse(self, filepath: str, content: str) -> dict:
        ext = Path(filepath).suffix
        patterns = self.PATTERNS.get(ext, {})
        symbols = []
        imports = []

        for kind, pattern in patterns.items():
            matches = re.findall(pattern, content)
            for m in matches:
                val = m if isinstance(m, str) else next((x for x in m if x), "")
                if val:
                    if kind == "import":
                        imports.append(val)
                    else:
                        symbols.append(val)

        return {
            "symbols": list(set(symbols)),
            "imports": list(set(imports)),
            "calls": [],
            "classes": [],
            "functions": [],
        }


# ── Main Indexer ───────────────────────────────────────────────────────────────

class CodensaIndexer:
    """
    Builds a GraphRAG knowledge store for a project directory.

    Storage layout (inside .codensa/):
      graph.json         - serialised NetworkX graph
      meta.json          - project metadata, file hashes, last-indexed timestamp
      summary.md         - human + LLM-readable project summary
      chroma/            - ChromaDB vector store
    """

    def __init__(self, project_root: str):
        self.root = Path(project_root).resolve()
        self.store_dir = self.root / ".codensa"
        self.store_dir.mkdir(exist_ok=True)

        self.graph_path = self.store_dir / "graph.json"
        self.meta_path = self.store_dir / "meta.json"
        self.summary_path = self.store_dir / "summary.md"
        self.vector_path = self.store_dir / "vectors.pkl"

        self.graph = nx.DiGraph()
        self.meta: dict = {}

        self.py_parser = PythonASTParser()
        self.generic_parser = GenericParser()

        # Self-contained TF-IDF vector store (no external model downloads)
        self._chunks: list[dict] = []
        self._tfidf = None
        self._matrix = None

    # ── Public API ─────────────────────────────────────────────────────────────

    def is_indexed(self) -> bool:
        return self.meta_path.exists() and self.graph_path.exists()

    def needs_reindex(self) -> bool:
        """Return True if any tracked files have changed."""
        if not self.is_indexed():
            return True
        meta = self._load_meta()
        for fpath, old_hash in meta.get("file_hashes", {}).items():
            if not Path(fpath).exists():
                return True
            if file_hash(fpath) != old_hash:
                return True
        return False

    def index(self, force: bool = False, verbose: bool = True) -> dict:
        """Full index run. Returns stats."""
        if self.is_indexed() and not force and not self.needs_reindex():
            if verbose:
                print("[codensa] Index is up to date. Skipping.")
            return self._load_meta()

        if verbose:
            print(f"[codensa] Indexing {self.root} ...")

        t0 = time.time()
        files = self._collect_files()
        file_hashes = {}
        file_summaries = []

        self.graph = nx.DiGraph()
        all_chunks: list[dict] = []

        for fpath in files:
            rel = str(Path(fpath).relative_to(self.root))
            try:
                size_kb = os.path.getsize(fpath) / 1024
                if size_kb > MAX_FILE_SIZE_KB:
                    continue

                with open(fpath, encoding="utf-8", errors="ignore") as f:
                    content = f.read()

                if not content.strip():
                    continue

                fhash = file_hash(fpath)
                file_hashes[fpath] = fhash

                # Parse symbols
                ext = Path(fpath).suffix
                if ext == ".py":
                    parsed = self.py_parser.parse(fpath, content)
                else:
                    parsed = self.generic_parser.parse(fpath, content)

                # Add file node to graph
                self.graph.add_node(rel, type="file", ext=ext,
                                    size_kb=round(size_kb, 1),
                                    symbols=parsed["symbols"],
                                    imports=parsed["imports"])

                # Add symbol nodes and edges
                for sym in parsed["symbols"]:
                    sym_id = f"{rel}::{sym}"
                    self.graph.add_node(sym_id, type="symbol", file=rel)
                    self.graph.add_edge(rel, sym_id, rel="defines")

                # Add import edges (cross-file)
                for imp in parsed["imports"]:
                    self.graph.add_edge(rel, imp, rel="imports")

                # Build per-file summary line
                classes_str = ", ".join(c["name"] for c in parsed["classes"][:5])
                funcs_str = ", ".join(f["name"] for f in parsed["functions"][:8])
                summary_line = f"- `{rel}` ({round(size_kb, 1)}KB)"
                if classes_str:
                    summary_line += f" | classes: {classes_str}"
                if funcs_str:
                    summary_line += f" | fns: {funcs_str}"
                file_summaries.append(summary_line)

                # Chunk content for vector store
                chunks = self._chunk_content(content, rel)
                for i, chunk in enumerate(chunks):
                    all_chunks.append({"text": chunk["text"], "file": rel, "chunk": i, "ext": ext})

            except Exception as e:
                if verbose:
                    print(f"  [skip] {rel}: {e}")

        # Build TF-IDF vector index
        self._chunks = all_chunks
        if all_chunks:
            from sklearn.feature_extraction.text import TfidfVectorizer
            self._tfidf = TfidfVectorizer(
                max_features=50000,
                ngram_range=(1, 2),
                sublinear_tf=True,
                min_df=1,
            )
            self._matrix = self._tfidf.fit_transform([c["text"] for c in all_chunks])
        # Persist to disk
        with open(self.vector_path, "wb") as f:
            pickle.dump({"chunks": self._chunks, "tfidf": self._tfidf, "matrix": self._matrix}, f)

        # Compute project-level stats
        stats = self._compute_stats(files, file_summaries)

        # Save graph
        nx.node_link_data(self.graph, edges="edges")
        graph_data = nx.node_link_data(self.graph, edges="edges")
        with open(self.graph_path, "w") as f:
            json.dump(graph_data, f)

        # Save summary markdown
        summary_md = self._build_summary_md(stats, file_summaries)
        with open(self.summary_path, "w") as f:
            f.write(summary_md)

        # Save meta
        elapsed = round(time.time() - t0, 2)
        meta = {
            "project_root": str(self.root),
            "indexed_at": time.time(),
            "elapsed_s": elapsed,
            "file_count": len(file_hashes),
            "chunk_count": len(all_chunks),
            "node_count": self.graph.number_of_nodes(),
            "edge_count": self.graph.number_of_edges(),
            "file_hashes": file_hashes,
            "stats": stats,
        }
        with open(self.meta_path, "w") as f:
            json.dump(meta, f, indent=2)

        if verbose:
            print(f"[codensa] Done in {elapsed}s — "
                  f"{len(file_hashes)} files, {len(all_chunks)} chunks, "
                  f"{self.graph.number_of_nodes()} graph nodes")

        return meta

    def load(self):
        """Load graph, meta and vector store from disk."""
        if self.graph_path.exists():
            with open(self.graph_path) as f:
                data = json.load(f)
            self.graph = nx.node_link_graph(data, edges="edges")
        self.meta = self._load_meta()
        if self.vector_path.exists():
            with open(self.vector_path, "rb") as f:
                vdata = pickle.load(f)
            self._chunks = vdata["chunks"]
            self._tfidf = vdata["tfidf"]
            self._matrix = vdata["matrix"]

    # ── Query API ──────────────────────────────────────────────────────────────

    def query(self, question: str, top_k: int = 6) -> list[dict]:
        """Semantic search over indexed chunks using TF-IDF cosine similarity."""
        if not self._chunks or self._tfidf is None or self._matrix is None:
            # Try loading from disk
            if self.vector_path.exists():
                with open(self.vector_path, "rb") as f:
                    data = pickle.load(f)
                self._chunks = data["chunks"]
                self._tfidf = data["tfidf"]
                self._matrix = data["matrix"]
            else:
                return []
        from sklearn.metrics.pairwise import cosine_similarity
        import numpy as np
        q_vec = self._tfidf.transform([question])
        scores = cosine_similarity(q_vec, self._matrix)[0]
        top_indices = np.argsort(scores)[::-1][:top_k]
        hits = []
        for i in top_indices:
            if scores[i] > 0:
                hits.append({
                    "text": self._chunks[i]["text"],
                    "file": self._chunks[i]["file"],
                    "score": round(float(scores[i]), 3),
                })
        return hits

    def get_file_graph(self, filepath: str) -> dict:
        """Return neighbours of a file node in the graph."""
        rel = str(Path(filepath).relative_to(self.root)) if os.path.isabs(filepath) else filepath
        if rel not in self.graph:
            return {}
        node = dict(self.graph.nodes[rel])
        predecessors = list(self.graph.predecessors(rel))
        successors = list(self.graph.successors(rel))
        return {"file": rel, "node": node, "imported_by": predecessors, "imports": successors}

    def get_summary(self) -> str:
        if self.summary_path.exists():
            return self.summary_path.read_text()
        return "Project not yet indexed."

    def get_symbol(self, symbol: str) -> list[dict]:
        """Find which files define a symbol."""
        results = []
        for node, data in self.graph.nodes(data=True):
            if data.get("type") == "symbol" and symbol.lower() in node.lower():
                results.append({"symbol": node, "file": data.get("file")})
        return results

    def search_files(self, pattern: str) -> list[str]:
        """Find file nodes matching a glob-style pattern."""
        import fnmatch
        return [
            n for n, d in self.graph.nodes(data=True)
            if d.get("type") == "file" and fnmatch.fnmatch(n, f"*{pattern}*")
        ]

    # ── Internal helpers ───────────────────────────────────────────────────────

    def _collect_files(self) -> list[str]:
        files = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            # Prune ignored dirs in-place
            dirnames[:] = [
                d for d in dirnames
                if d not in IGNORE_DIRS and not d.startswith(".")
            ]
            for fname in filenames:
                if Path(fname).suffix in SUPPORTED_EXTENSIONS:
                    files.append(os.path.join(dirpath, fname))
        return files

    def _chunk_content(self, content: str, filepath: str, chunk_tokens: int = 400) -> list[dict]:
        """Split content into overlapping token chunks."""
        try:
            enc = tiktoken.get_encoding("cl100k_base")
            tokens = enc.encode(content)
            chunks = []
            step = chunk_tokens - 50  # 50-token overlap
            for i in range(0, len(tokens), step):
                chunk_tokens_slice = tokens[i: i + chunk_tokens]
                text = enc.decode(chunk_tokens_slice)
                chunks.append({"text": f"[{filepath}]\n{text}", "start": i})
            return chunks or [{"text": f"[{filepath}]\n{content[:1000]}", "start": 0}]
        except Exception:
            return [{"text": f"[{filepath}]\n{content[:2000]}", "start": 0}]

    def _compute_stats(self, files: list[str], file_summaries: list[str]) -> dict:
        ext_counts: dict[str, int] = {}
        for f in files:
            ext = Path(f).suffix
            ext_counts[ext] = ext_counts.get(ext, 0) + 1

        # Detect project type
        project_types = []
        all_files_lower = " ".join(files).lower()
        if "package.json" in all_files_lower:
            project_types.append("Node.js")
        if "pyproject.toml" in all_files_lower or "setup.py" in all_files_lower or "requirements" in all_files_lower:
            project_types.append("Python")
        if "go.mod" in all_files_lower:
            project_types.append("Go")
        if "pom.xml" in all_files_lower:
            project_types.append("Java/Maven")
        if "dockerfile" in all_files_lower:
            project_types.append("Docker")
        if "terraform" in all_files_lower or ".tf" in all_files_lower:
            project_types.append("Terraform/IaC")
        if "serverless.yml" in all_files_lower:
            project_types.append("Serverless")

        return {
            "file_count": len(files),
            "ext_counts": ext_counts,
            "project_types": project_types,
            "top_files": file_summaries[:30],
        }

    def _build_summary_md(self, stats: dict, file_summaries: list[str]) -> str:
        lines = [
            f"# Project Context: {self.root.name}",
            f"> Indexed: {time.strftime('%Y-%m-%d %H:%M:%S')} | "
            f"{stats['file_count']} files | {self.graph.number_of_nodes()} graph nodes",
            "",
            "## Project Types",
            ", ".join(stats["project_types"]) or "Unknown",
            "",
            "## Language Distribution",
        ]
        for ext, count in sorted(stats["ext_counts"].items(), key=lambda x: -x[1]):
            lines.append(f"- `{ext}`: {count} files")
        lines += ["", "## File Map (top 50)", ""]
        lines += file_summaries[:50]
        lines += ["", "## Graph Stats", f"- Nodes: {self.graph.number_of_nodes()}", f"- Edges: {self.graph.number_of_edges()}"]
        return "\n".join(lines)

    def _load_meta(self) -> dict:
        if self.meta_path.exists():
            with open(self.meta_path) as f:
                return json.load(f)
        return {}
