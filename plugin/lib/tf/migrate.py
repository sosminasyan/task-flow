"""Projects on task-flow v4 move to 2.0 on first open, with nothing lost.
Task files (.md) become rows of the task store; the old files are kept in tasks/v4-migrated/.
The v4 task file format is read in its English form (Level:, Point before task:, Stopped at:, ## Plan, ### Phase N — …)."""
from __future__ import annotations

import re
import shutil
from pathlib import Path

from . import paths
from .store import Store

STRUCT = "v5"
_STATUS = {"x": "done", "X": "done", "-": "skipped", "!": "failed", "~": "doing", " ": "todo"}
_LEVEL = {"small": "small", "normal": "normal", "complex": "complex"}


def version(root: Path) -> str | None:
    f = paths.project_dir(root) / "PASSPORT.md"
    try:
        m = re.search(r"^Structure:\s*(v\d+)", f.read_text(encoding="utf-8"), re.M)
    except OSError:
        return None
    return m.group(1) if m else None


def needs_migration(root: Path) -> bool:
    if not paths.project_dir(root).is_dir():
        return False
    v = version(root)
    return v is not None and v != STRUCT and not list(paths.state_dir(root).glob("task-*.json"))


def parse_v4_task(text: str) -> dict:
    lines = text.splitlines()
    title = lines[0].lstrip("# ").strip() if lines else "Task"
    head = "\n".join(lines[:6])
    level = next((v for k, v in _LEVEL.items() if re.search(rf"Level:[^|\n]*\b{k}", head, re.I)), "normal")
    base = (re.search(r"Point before task:\s*([0-9a-f]{6,40})", head) or [None, ""])[1]
    stopped = (re.search(r"Stopped at:\s*(.+)", head) or [None, ""])[1].strip()
    sections: dict[str, list[str]] = {}
    cur = None
    for ln in lines[1:]:
        m = re.match(r"^##\s+(.+)", ln)
        if m:
            cur = m.group(1).strip().lower()
            sections[cur] = []
        elif cur is not None:
            sections[cur].append(ln)

    def sec(*names: str) -> str:
        for k, v in sections.items():
            if any(k.startswith(n) for n in names):
                return "\n".join(v).strip()
        return ""

    phases: list[dict] = []
    for ln in (sections.get("plan") or sections.get("checklist") or []):
        m = re.match(r"^###\s*(?:Phase\s*\d+\s*[—\-:]*\s*)?(.*)", ln)
        if m:
            phases.append({"title": m.group(1).strip() or f"Phase {len(phases) + 1}", "steps": []})
            continue
        m = re.match(r"^\s*-\s*\[(.)\]\s*(?:\d+(?:\.\d+)?\.?\s+)?(.+)", ln)
        if m:
            if not phases:
                phases.append({"title": "Plan", "steps": []})
            phases[-1]["steps"].append({"title": m.group(2).strip(), "status": _STATUS.get(m.group(1), "todo")})
    phases = [p for p in phases if p["steps"]]
    journal = [re.sub(r"^\s*-\s*", "", ln) for ln in sections.get("journal", []) if ln.strip().startswith("-")]
    addenda = [re.sub(r"^\s*-\s*", "", ln) for k, v in sections.items() if k.startswith(("addenda", "user addenda")) for ln in v if ln.strip().startswith("-")]
    decisions = [re.sub(r"^\s*-\s*", "", ln) for k, v in sections.items() if k.startswith("decisions") for ln in v if ln.strip().startswith("-")]
    return {"title": title, "level": level, "base_commit": base, "stopped_at": stopped,
            "summary": sec("summary"), "goal": sec("task"), "approach": sec("approach"),
            "phases": phases, "journal": journal, "addenda": addenda, "decisions": decisions}


def migrate(root: Path) -> dict:
    """v4 -> 2.0. Safe to call again: does nothing once the project is on the new structure."""
    root = Path(root)
    pd = paths.project_dir(root)
    if not needs_migration(root):
        return {"migrated": False}
    paths.project_id(root)
    store = Store(root)
    tasks_dir, moved, created = pd / "tasks", [], []
    old_dir = tasks_dir / "v4-migrated"
    files = sorted(f for f in tasks_dir.glob("*.md") if not f.name.startswith("DONE_")) if tasks_dir.is_dir() else []
    for f in files:
        t = parse_v4_task(f.read_text(encoding="utf-8"))
        tid = store.create_task(t["title"], t["level"], t["summary"], t["goal"], t["approach"],
                                [{"title": p["title"], "steps": [{"title": s["title"]} for s in p["steps"]]} for p in t["phases"]] or None,
                                base_commit=t["base_commit"])
        view = store.task_view(tid)
        flat_old = [s for p in t["phases"] for s in p["steps"]]
        flat_new = [s for p in view["phases"] for s in p["steps"]]
        for old, new in zip(flat_old, flat_new):
            if old["status"] != "todo":
                store.con.execute("UPDATE step SET status=? WHERE id=?", (old["status"], new["id"]))
        for kind, items in (("log", t["journal"]), ("addendum", t["addenda"]), ("decision", t["decisions"])):
            for text in items:
                store.log(tid, f"[from v4] {text}", kind=kind, export=False)
        any_done = any(s["status"] != "todo" for s in flat_old)
        store.set_task(tid, status="active" if any_done else "queue", stopped_at=t["stopped_at"])
        old_dir.mkdir(exist_ok=True)
        shutil.move(str(f), str(old_dir / f.name))
        moved.append(f.name)
        created.append(tid)
    if not created:
        store._export_queue()
    store.close()
    _bump_passport(pd / "PASSPORT.md")
    _refresh_claude_block(root)
    _ensure_gitignore(root)
    return {"migrated": True, "tasks": len(created), "kept_old_files": [f".project/tasks/v4-migrated/{n}" for n in moved]}


def _bump_passport(f: Path) -> None:
    try:
        s = f.read_text(encoding="utf-8")
    except OSError:
        return
    s2 = re.sub(r"^Structure:\s*v\d+", f"Structure: {STRUCT} (task-flow 2.0)", s, count=1, flags=re.M)
    if s2 != s:
        f.write_text(s2, encoding="utf-8", newline="\n")


def _refresh_claude_block(root: Path) -> None:
    """The v4 skill wrote its own block into CLAUDE.md; replace exactly that block with the 2.0 one."""
    f = root / "CLAUDE.md"
    try:
        s = f.read_text(encoding="utf-8")
    except OSError:
        return
    if "tf_*" in s:
        return
    s2, n = re.subn(r"## Project memory \(task-flow\)\n(?:(?!\n## ).)*?Git history is untouchable[^\n]*\n?", lambda m: CLAUDE_BLOCK, s,
                    count=1, flags=re.S)
    if n:
        f.write_text(s2, encoding="utf-8", newline="\n")


def _ensure_gitignore(root: Path) -> None:
    f = root / ".gitignore"
    want = [".project/tf.db", ".project/tf.db-wal", ".project/tf.db-shm"]
    try:
        cur = f.read_text(encoding="utf-8") if f.exists() else ""
    except OSError:
        return
    add = [w for w in want if w not in cur.splitlines()]
    if add:
        f.write_text(cur + ("" if cur.endswith("\n") or not cur else "\n") + "\n".join(add) + "\n", encoding="utf-8", newline="\n")


PASSPORT_TEMPLATE = """# PASSPORT: {name}
Structure: v5 (task-flow 2.0) | Updated: {date}
Project rules: RULES.md (mandatory)
Queue: QUEUE.md (generated from the task store)

## Purpose
{about}

## Stack and run
- Language/frameworks/DB: none yet
- Run: none yet | Tests: none yet
- Where it runs: none yet
- Skills: none

## Structure
- none yet

## How it works
none yet

## Modules → modules/
- none yet

## Servers → servers/
- none

## External services → knowledge/
- none

## Main decisions (details → decisions.md)
- none yet

## State
- Works: nothing yet
- In progress: see QUEUE.md
- Known problems: —
"""
RULES_TEMPLATE = """# PROJECT RULES — always mandatory, above any task
Change or delete them only on the owner's direct command.

## ALWAYS

## NEVER
"""
CLAUDE_BLOCK = """## Project memory (task-flow)
@.project/RULES.md
The rules above are always mandatory, above any task.
Work by the task-flow 2.0 skill (`taskflow:task-flow`): every message with a task, an addendum or a fix goes through it.
Tasks and the queue only through the tf_* tools (the task store); the files in .project/tasks and QUEUE.md are generated automatically.
Git history is untouchable: only new save points, rollback only via git revert.
"""


def init_project(root: Path, name: str, about: str = "") -> dict:
    """A fresh project: .project/ skeleton, git, protections. Existing files are never overwritten."""
    import time

    from . import gitx
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    pd = paths.project_dir(root)
    made = []
    for sub in ("modules", "servers", "knowledge", "tasks", "state", "reports"):
        (pd / sub).mkdir(parents=True, exist_ok=True)

    def put(f: Path, text: str) -> None:
        if not f.exists():
            f.write_text(text, encoding="utf-8", newline="\n")
            made.append(f.relative_to(root).as_posix())

    put(pd / "PASSPORT.md", PASSPORT_TEMPLATE.format(name=name, date=time.strftime("%Y-%m-%d"), about=about or "none yet"))
    put(pd / "RULES.md", RULES_TEMPLATE)
    put(pd / "decisions.md", "# Decision log (newest first)\n")
    put(pd / "backlog.md", "# Later\n")
    put(pd / "recovery.md", "# How to bring the project up from scratch (project part of RECOVERY)\nnot filled in yet: how to run it, "
        "what environment it needs, which variables and where to get the secrets, which servers.\n")
    put(pd / "reports" / ".gitkeep", "")
    cm = root / "CLAUDE.md"
    if not cm.exists():
        put(cm, CLAUDE_BLOCK)
    elif "Project memory (task-flow)" not in cm.read_text(encoding="utf-8"):
        cm.write_text(cm.read_text(encoding="utf-8").rstrip() + "\n\n" + CLAUDE_BLOCK, encoding="utf-8", newline="\n")
    gi = root / ".gitignore"
    if not gi.exists():
        put(gi, ".env\n.env.*\n*.key\n*.pem\nnode_modules/\nvenv/\n.venv/\n__pycache__/\n*.pyc\n.claude/settings.local.json\n")
    _ensure_gitignore(root)
    pid = paths.project_id(root)
    if not gitx.is_repo(root):
        gitx.git(root, "init", "-q")
    return {"id": pid, "root": str(root), "created": made}
