"""Context collector: for a plan step, find the files and functions the executor needs,
so it does not burn tokens searching. Python import graph + module notes; no model."""
from __future__ import annotations

import ast
import re
from pathlib import Path

from . import paths

SKIP_DIRS = {".git", "node_modules", "venv", ".venv", "__pycache__", "dist", "build", ".project", ".pytest_cache",
             ".mypy_cache", ".ruff_cache", "site-packages"}


def py_files(root: Path, limit: int = 4000) -> list[Path]:
    out: list[Path] = []
    stack = [root]
    while stack and len(out) < limit:
        d = stack.pop()
        try:
            for e in sorted(d.iterdir()):
                if e.is_dir():
                    if e.name not in SKIP_DIRS and not e.name.startswith("."):
                        stack.append(e)
                elif e.suffix == ".py":
                    out.append(e)
        except OSError:
            continue
    return out


def _module_name(root: Path, f: Path) -> str:
    rel = f.relative_to(root).with_suffix("")
    parts = list(rel.parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _parse(f: Path) -> ast.Module | None:
    try:
        return ast.parse(f.read_text(encoding="utf-8", errors="replace"))
    except (SyntaxError, OSError, ValueError):
        return None


def imports_of(root: Path, f: Path, known: dict[str, Path]) -> set[Path]:
    """Project files that `f` imports (absolute and relative imports resolved against `known`)."""
    tree = _parse(f)
    if tree is None:
        return set()
    me = _module_name(root, f).split(".")
    pkg = me if f.name == "__init__.py" else me[:-1]
    found: set[Path] = set()

    def add(name: str) -> None:
        parts = name.split(".")
        for i in range(len(parts), 0, -1):       # a.b.c -> a.b.c, a.b, a ; also by suffix for src-layouts
            cand = ".".join(parts[:i])
            if cand in known:
                found.add(known[cand])
                return
            for mod, path in known.items():
                if mod.endswith("." + cand):
                    found.add(path)
                    return

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                add(a.name)
        elif isinstance(node, ast.ImportFrom):
            base = pkg[: len(pkg) - (node.level - 1)] if node.level else []
            mod = ".".join([*base, *(node.module.split(".") if node.module else [])])
            if mod:
                add(mod)
            for a in node.names:
                if mod:
                    add(f"{mod}.{a.name}")
    found.discard(f)
    return found


def outline(f: Path, max_items: int = 40) -> list[str]:
    """`def name (line)` / `class Name (line)` with methods — a map of the file instead of the file."""
    tree = _parse(f)
    if tree is None:
        return []
    out: list[str] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append(f"def {node.name}  :{node.lineno}")
        elif isinstance(node, ast.ClassDef):
            methods = [n.name for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
            out.append(f"class {node.name}  :{node.lineno}" + (f"  [{', '.join(methods[:12])}]" if methods else ""))
    return out[:max_items]


def module_notes(root: Path, files: list[str]) -> list[str]:
    """Memory files in .project/modules whose header says they describe one of `files`."""
    hits = []
    for md in sorted((paths.project_dir(root) / "modules").glob("*.md")):
        try:
            first = md.read_text(encoding="utf-8").splitlines()[0]
        except (OSError, IndexError):
            continue
        m = re.search(r"Describes:\s*(.+)", first)
        if not m:
            continue
        described = [x.strip(" `").replace("\\", "/").rstrip("/") for x in re.split(r"[,;]", m.group(1))]
        if any(f.replace("\\", "/").startswith(d) for f in files for d in described if d):
            hits.append(f".project/modules/{md.name}")
    return hits


def pack(root: str | Path, files: list[str], max_related: int = 12) -> dict:
    """Everything worth handing to an executor for a step that touches `files`."""
    root = Path(root)
    all_py = py_files(root)
    known = {_module_name(root, f): f for f in all_py}
    targets = [root / f for f in files if (root / f).exists()]
    missing = [f for f in files if not (root / f).exists()]
    uses: set[Path] = set()
    for t in targets:
        if t.suffix == ".py":
            uses |= imports_of(root, t, known)
    used_by: set[Path] = set()
    tset = set(targets)
    if any(t.suffix == ".py" for t in targets) and len(all_py) <= 1500:
        for f in all_py:
            if f not in tset and imports_of(root, f, known) & tset:
                used_by.add(f)
    rel = lambda p: p.relative_to(root).as_posix()  # noqa: E731
    tests = sorted(rel(f) for f in used_by if f.name.startswith("test_") or "tests" in f.parts)
    return {
        "files": [{"path": rel(t), "lines": _lines(t), "outline": outline(t) if t.suffix == ".py" else []} for t in targets],
        "new_files": missing,
        "imports": sorted(rel(f) for f in uses - tset)[:max_related],
        "used_by": sorted(rel(f) for f in used_by if rel(f) not in tests)[:max_related],
        "tests": tests[:max_related],
        "notes": module_notes(root, files),
    }


def _lines(f: Path) -> int:
    try:
        with f.open("rb") as h:
            return sum(1 for _ in h)
    except OSError:
        return 0


def render(p: dict) -> str:
    L: list[str] = []
    for f in p["files"]:
        L.append(f"- {f['path']} ({f['lines']} lines)")
        L += [f"    {o}" for o in f["outline"]]
    if p["new_files"]:
        L.append("Create: " + ", ".join(p["new_files"]))
    for key, title in (("imports", "Uses"), ("used_by", "Used by"), ("tests", "Tests"), ("notes", "Module memory")):
        if p[key]:
            L.append(f"{title}: " + ", ".join(p[key]))
    return "\n".join(L)
