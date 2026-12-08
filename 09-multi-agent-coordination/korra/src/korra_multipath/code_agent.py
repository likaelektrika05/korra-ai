"""
Filename: code_agent.py
Author: Lia Surguladze
Course: COMPE 475, Fall 2026 - Project 14

CODE ANALYSIS AGENT  (analogy: the arithmetic-logical path; it computes on its
operands and produces new values, without touching the student database)

Single responsibility: compute facts about source code or text files.
    analyze_python      parse Python source (inline or file) and compute metrics:
                        lines, functions, classes, imports, cyclomatic complexity
    file_statistics     line/word/char/byte counts from the Project 07 C tool,
                        called through the Project 08 wrapper (analyze_file_statistics)
    analyze_file        file_statistics + analyze_python when the file is .py
    extract_references  course codes and emails that appear in the code's string
                        literals (feeds the combined code -> database path)

Reused component: tools/file_stats_tool.py + the compiled file_stats binary
(Project 07/08), through its documented @tool interface.

Agent-specific state (configuration only, read once): SAMPLES_DIR, the only
folder files may be read from, and the size limit. Paths outside SAMPLES_DIR
(for example ../.env) are refused, so the agent cannot be used to read secrets.
"""

from __future__ import annotations

import ast
import importlib.util
import os
import re
from pathlib import Path

from korra_multipath.base import AgentFailure, SpecializedAgent
from korra_multipath.contracts import AgentRequest

ROOT = Path(__file__).resolve().parents[3]
SAMPLES_DIR = Path(os.getenv("SAMPLES_DIR", ROOT / "samples")).resolve()
TOOLS_DIR = Path(os.getenv("TOOLS_DIR", ROOT / "korra" / "tools")).resolve()
ALLOWED_SUFFIXES = {".py", ".c", ".h", ".txt", ".md", ".s", ".asm"}
MAX_BYTES = 64 * 1024
MAX_INLINE_CHARS = 8000
COURSE_RE = re.compile(r"\b([A-Z]{2,6}\s?\d{3}[A-Z]?)\b")
EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b")
BRANCH_NODES = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.IfExp,
                ast.With, ast.Assert, ast.comprehension, ast.Match)


def _load_file_stats_tool():
    """Import the Project 08 wrapper from TOOLS_DIR (it locates the C binary beside itself)."""
    spec = importlib.util.spec_from_file_location("file_stats_tool",
                                                  TOOLS_DIR / "file_stats_tool.py")
    if spec is None or not (TOOLS_DIR / "file_stats_tool.py").is_file():
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.analyze_file_statistics


def _complexity(node: ast.AST) -> int:
    """McCabe-style: 1 + decision points (branches, loops, handlers, boolean operators)."""
    score = 1
    for n in ast.walk(node):
        if isinstance(n, BRANCH_NODES):
            score += 1
        elif isinstance(n, ast.BoolOp):
            score += len(n.values) - 1
    return score


class CodeAnalysisAgent(SpecializedAgent):
    path = "code"
    reused_component = "tools/file_stats_tool.py + file_stats C binary (Project 07/08)"

    def __init__(self, samples_dir: Path | None = None):
        self.samples_dir = (samples_dir or SAMPLES_DIR).resolve()
        self._file_stats = _load_file_stats_tool()
        self.operations = {
            "analyze_python": self.analyze_python, "file_statistics": self.file_statistics,
            "analyze_file": self.analyze_file, "extract_references": self.extract_references,
        }

    # ---------------------------------------------------------------- helpers
    def resolve(self, name: str) -> Path:
        """Map a user-supplied file name to a path inside SAMPLES_DIR, or refuse."""
        name = (name or "").strip().strip("'\"`").replace("\\", "/")
        if not name:
            raise AgentFailure("missing_parameter", "parameter 'file' is required")
        if name.startswith("samples/"):
            name = name[len("samples/"):]
        target = (self.samples_dir / name).resolve()
        if target != self.samples_dir and self.samples_dir not in target.parents:
            raise AgentFailure("path_not_allowed",
                               "only files inside the samples folder can be analyzed",
                               status="refused")
        if target.name.startswith(".env"):
            raise AgentFailure("path_not_allowed", "configuration files cannot be analyzed",
                               status="refused")
        if not target.is_file():
            raise AgentFailure("file_not_found", f"no file samples/{name}", status="not_found")
        if target.suffix.lower() not in ALLOWED_SUFFIXES:
            raise AgentFailure("unsupported_file_type",
                               f"{target.suffix or 'no extension'} files are not analyzed; "
                               f"allowed: {sorted(ALLOWED_SUFFIXES)}")
        if target.stat().st_size > MAX_BYTES:
            raise AgentFailure("file_too_large", f"file is larger than {MAX_BYTES} bytes")
        return target

    def _source(self, params: dict) -> tuple[str, str]:
        """Return (label, text) from params['source'] (inline) or params['file']."""
        if params.get("source"):
            src = str(params["source"])
            if len(src) > MAX_INLINE_CHARS:
                raise AgentFailure("file_too_large",
                                   f"inline code is longer than {MAX_INLINE_CHARS} characters")
            return "(inline code)", src
        target = self.resolve(params.get("file", ""))
        return f"samples/{target.relative_to(self.samples_dir).as_posix()}", \
            target.read_text(encoding="utf-8", errors="replace")

    # ---------------------------------------------------------------- operations
    def analyze_python(self, req: AgentRequest) -> dict:
        label, src = self._source(req.params)
        try:
            tree = ast.parse(src)
        except SyntaxError as exc:
            raise AgentFailure("syntax_error",
                               f"{label} is not valid Python: {exc.msg} at line {exc.lineno}")
        lines = src.splitlines()
        functions = [{"name": n.name, "line": n.lineno, "args": len(n.args.args),
                      "length": (n.end_lineno or n.lineno) - n.lineno + 1,
                      "complexity": _complexity(n)}
                     for n in ast.walk(tree)
                     if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        imports = sorted({a.name.split(".")[0] for n in ast.walk(tree)
                          if isinstance(n, (ast.Import, ast.ImportFrom))
                          for a in (n.names if isinstance(n, ast.Import)
                                    else [ast.alias(name=n.module or "")])} - {""})
        return {"source": label, "language": "python",
                "total_lines": len(lines),
                "blank_lines": sum(1 for l in lines if not l.strip()),
                "comment_lines": sum(1 for l in lines if l.strip().startswith("#")),
                "functions": functions,
                "classes": [n.name for n in ast.walk(tree) if isinstance(n, ast.ClassDef)],
                "imports": imports,
                "module_complexity": _complexity(tree),
                "most_complex_function": max(functions, key=lambda f: f["complexity"])["name"]
                if functions else None}

    def file_statistics(self, req: AgentRequest) -> dict:
        target = self.resolve(req.params.get("file", ""))
        if self._file_stats is None:
            raise AgentFailure("tool_unavailable", "the file_stats tool is not installed")
        out = self._file_stats.invoke({"filename": str(target)})
        if out.get("status") != "success":
            code = "tool_unavailable" if "build" in str(out.get("error", "")) else "tool_failure"
            raise AgentFailure(code, f"file_stats: {out.get('error', 'failed')}")
        return {"source": f"samples/{target.relative_to(self.samples_dir).as_posix()}",
                "lines": out["lines"], "words": out["words"],
                "characters": out["characters"], "size_bytes": out["size_bytes"],
                "computed_by": "file_stats (C)"}

    def analyze_file(self, req: AgentRequest) -> dict:
        target = self.resolve(req.params.get("file", ""))
        data = {"file_statistics": self.file_statistics(req)}
        if target.suffix.lower() == ".py":
            data["python"] = self.analyze_python(req)
        return data

    def extract_references(self, req: AgentRequest) -> dict:
        label, src = self._source(req.params)
        texts = [src]
        if label.endswith(".py") or req.params.get("source"):
            try:   # prefer string literals only, so identifiers/comments are ignored
                texts = [n.value for n in ast.walk(ast.parse(src))
                         if isinstance(n, ast.Constant) and isinstance(n.value, str)]
            except SyntaxError as exc:
                raise AgentFailure("syntax_error",
                                   f"{label} is not valid Python: {exc.msg} at line {exc.lineno}")
        blob = "\n".join(texts)
        codes = sorted({c.replace(" ", "") for c in COURSE_RE.findall(blob)})
        emails = sorted({e.lower() for e in EMAIL_RE.findall(blob)})
        return {"source": label, "course_codes": codes, "emails": emails,
                "reference_count": len(codes) + len(emails)}
