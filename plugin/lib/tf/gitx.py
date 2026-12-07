"""Git: save points and digests. History only moves forward — nothing here rewrites it."""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

TRANSIENT = ("index.lock", "unable to access", "could not lock", "resource temporarily", "timed out", "permission denied")


def git(root: str | Path, *args: str, check: bool = True, timeout: int = 120) -> str:
    """Run git; wait and retry on transient failures (a locked index is not a logic error)."""
    last = ""
    for attempt in range(4):
        try:
            p = subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=str(root), capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=timeout, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            last = f"did not finish in {timeout} s"
            break
        if p.returncode == 0:
            return p.stdout.strip()
        last = (p.stderr or p.stdout).strip()
        if not any(t in last.lower() for t in TRANSIENT):
            break
        time.sleep(1.5 * (attempt + 1))
    if check:
        raise RuntimeError(f"git {' '.join(args[:2])}: {last[:400]}")
    return ""


def is_repo(root: str | Path) -> bool:
    return (Path(root) / ".git").exists()


EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"     # git's empty tree: "since the very beginning"


def head(root: str | Path) -> str:
    return git(root, "rev-parse", "--short", "HEAD", check=False)


BIG_FILE = 50 * 1024 * 1024        # one new file above this is data or a build, not source code
BIG_TOTAL = 400 * 1024 * 1024      # all new files of one save point together


def big_untracked(root: str | Path) -> list[dict]:
    """New (untracked, not ignored) files too heavy for a save point: [{path, mb, spec}].

    A folder of data or a build dropped into the project must not get into history by accident,
    nor hang the save for minutes (both happened). Heavy single files are left out; when the rest
    is still too much, the heaviest folders are left out too."""
    out = git(root, "ls-files", "--others", "--exclude-standard", "-z", check=False, timeout=300)
    sizes = []
    for p in out.split("\0"):
        if not p.strip():
            continue
        try:
            sizes.append((os.path.getsize(os.path.join(str(root), p)), p))
        except OSError:
            continue
    skip = [(s, p, f":(exclude,literal){p}") for s, p in sizes if s >= BIG_FILE]
    rest = [(s, p) for s, p in sizes if s < BIG_FILE]
    total = sum(s for s, _ in rest)
    if total > BIG_TOTAL:
        folders: dict[str, int] = {}
        for s, p in rest:
            d = p.rsplit("/", 1)[0] if "/" in p else ""
            folders[d] = folders.get(d, 0) + s
        for d, s in sorted(folders.items(), key=lambda x: -x[1]):
            if total <= BIG_TOTAL:
                break
            skip.append((s, (d + "/*") if d else "*", f":(exclude,glob){d}/*" if d else ":(exclude,glob)*"))
            total -= s
    skip.sort(reverse=True)
    return [{"path": p, "mb": round(s / 1048576, 1), "spec": spec} for s, p, spec in skip]


def savepoint(root: str | Path, message: str, author_line: str = "", include_big: bool = False) -> dict:
    """Commit everything as a new save point. Returns {hash, files, skipped_big} or {hash: None} if nothing changed."""
    if not is_repo(root):
        git(root, "init", "-q")
    big = [] if include_big else big_untracked(root)
    specs = [b["spec"] for b in big]
    if len(specs) > 120:                       # a command line has its limits: leave out whole top folders instead
        tops = sorted({b["path"].split("/")[0] for b in big})
        specs = [f":(exclude,literal){t}" for t in tops]
    # the observer's scratch files never go into history; once .gitignore names them, naming them again is an error for git
    ignored = subprocess.run(["git", "-C", str(root), "check-ignore", "-q", ".project/state/observer/x"],
                             capture_output=True, timeout=60).returncode == 0
    git(root, "add", "-A", "--", ".", *([] if ignored else [":(exclude).project/state/observer"]), *specs, timeout=600)
    skipped = [{"path": b["path"], "mb": b["mb"]} for b in big]
    changed = [ln for ln in git(root, "diff", "--cached", "--name-only").splitlines() if ln.strip()]
    if not changed:
        return {"hash": None, "files": 0, "head": head(root), "skipped_big": skipped}
    msg = message.strip() + (f"\n\n{author_line}" if author_line else "")
    if not git(root, "config", "user.name", check=False):
        git(root, "config", "user.name", "Task-Flow")
        git(root, "config", "user.email", "task-flow@localhost")
    git(root, "commit", "-q", "-m", msg, timeout=600)
    return {"hash": head(root), "files": len(changed), "skipped_big": skipped}


def changed_files(root: str | Path, since: str) -> list[str]:
    out = git(root, "diff", "--name-only", f"{since}..HEAD", check=False)
    return [f for f in out.splitlines() if f.strip()]


def diff_digest(root: str | Path, since: str, max_chars: int = 24000, paths: list[str] | None = None) -> str:
    """What a reviewer needs: the stat, then the diff itself, cut to a budget (memory files left out)."""
    spec = [f"{since}..HEAD", "--", *(paths or ["."]), ":(exclude).project"]
    stat = git(root, "diff", "--stat", *spec, check=False)
    body = git(root, "diff", "--unified=2", "--no-color", *spec, check=False)
    if len(body) > max_chars:
        body = body[:max_chars] + f"\n… (cut, {len(body)} characters in all; full diff: git diff {since}..HEAD)"
    return f"{stat}\n\n{body}".strip()


def last_change(root: str | Path, path: str) -> str:
    """Date (YYYY-MM-DD) of the last commit that touched `path`."""
    return git(root, "log", "-1", "--format=%cs", "--", path, check=False)
