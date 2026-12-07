"""Free checks done by scripts, so no model spends tokens on them:
tests with a short digest, syntax/lint, file boundaries, tests-for-new-code, memory freshness."""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import gitx, paths

TRANSIENT = ("timed out", "connection reset", "temporarily unavailable", "being used by another process",
             "connection refused", "ssh:", "rate limit", "overloaded", "econnreset", "network is unreachable")


def _kill_tree(p: subprocess.Popen) -> None:
    """Stop the command and everything it started (a server, a database, a watcher)."""
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True, timeout=20, stdin=subprocess.DEVNULL)
        else:
            import os
            import signal
            os.killpg(os.getpgid(p.pid), signal.SIGKILL)
    except Exception:
        pass
    try:
        p.kill()
    except Exception:
        pass


def run_once(cmd: str, cwd: str | Path, timeout: int) -> tuple[str, int]:
    """One run with a hard time limit. Returns (output, exit code); 124 = did not finish in time.

    The output goes to a file, not a pipe, and the input is closed. With pipes a command that leaves
    something running (a server, a database) kept the pipe open and the wait never ended — a check
    "with a 300 s limit" hung a chat for half an hour. Inherited input was worse still: inside the
    MCP server it is the channel the app talks through."""
    import tempfile
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with tempfile.TemporaryFile() as f:
        try:
            p = subprocess.Popen(cmd, cwd=str(cwd), shell=True, stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT,
                                 creationflags=flags, start_new_session=sys.platform != "win32")
        except OSError as e:
            return f"could not start the command: {e}", 127
        try:
            code = p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(p)
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
            code = 124
        f.seek(0)
        out = f.read(2_000_000).decode("utf-8", errors="replace")
    if code == 124:
        out += (f"\nthe command did not finish in {timeout} s and was stopped together with everything it started. If it starts a server or a service "
                "that does not end by itself — check with a command that ends (a request to the server, the service status), not with the start itself.")
    return out, code


MAX_TIMEOUT = 1800


def run(cmd: str, cwd: str | Path, timeout: int = 900, retries: int = 2) -> dict:
    """Run a check command. Returns {ok, code, digest, seconds, transient}."""
    t0, out, code = time.time(), "", 1
    timeout = max(5, min(int(timeout or 900), MAX_TIMEOUT))
    for attempt in range(retries + 1):
        t1 = time.time()
        out, code = run_once(cmd, cwd, timeout)
        tail = "\n".join(out.lower().splitlines()[-20:])     # the reason of a failure is at the end; words deep in a test log are not it
        hiccup = code not in (0, 124) and any(t in tail for t in TRANSIENT)
        if not hiccup or time.time() - t1 > 60:
            break                                # a long run is not repeated: it would hold every other tool of this chat
        time.sleep(5 * (attempt + 1))        # a network hiccup is not a failed step: wait and repeat
    transient = hiccup
    return {"ok": code == 0, "code": code, "digest": digest(out, code == 0), "seconds": round(time.time() - t0, 1),
            "transient": transient, "timed_out": code == 124}


def digest(out: str, ok: bool, limit: int = 2500) -> str:
    """Only what failed and why. A passing run is one line."""
    lines = [ln.rstrip() for ln in out.splitlines() if ln.strip()]
    if not lines:
        return "no output" if ok else "failed with no output"
    summary = next((ln for ln in reversed(lines) if re.search(r"\b(passed|failed|error|errors|ok|FAILED|OK)\b", ln)), lines[-1])
    if ok:
        return summary.strip("= ")[:300]
    keep: list[str] = []
    fails = [ln for ln in lines if re.match(r"^(FAILED|ERROR)\s", ln)]
    keep += fails[:15]
    errs = [ln for ln in lines if re.match(r"^E\s", ln) or re.search(r"(Error|Exception|Traceback|assert)", ln)]
    for ln in errs[:25]:
        if ln not in keep:
            keep.append(ln)
    if not keep:
        keep = lines[-25:]
    text = "\n".join([summary.strip("= ")] + keep)
    return text[:limit] + ("\n… (cut)" if len(text) > limit else "")


def syntax(root: str | Path, files: list[str]) -> dict:
    """Cheapest possible gate: Python files compile; ruff adds real lint when it is installed."""
    py = [f for f in files if f.endswith(".py") and (Path(root) / f).exists()]
    problems: list[str] = []
    for f in py:
        try:
            compile((Path(root) / f).read_text(encoding="utf-8"), f, "exec")
        except SyntaxError as e:
            problems.append(f"{f}:{e.lineno}: {e.msg}")
        except (OSError, UnicodeDecodeError, ValueError) as e:
            problems.append(f"{f}: {e}")
    tool = "compile"
    if py and not problems and (shutil.which("ruff") or _has_module("ruff")):
        tool = "ruff"
        cmd = [sys.executable, "-m", "ruff", "check", "--quiet", "--output-format", "concise", *py]
        try:
            p = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=120, stdin=subprocess.DEVNULL)
            if p.returncode not in (0,):
                problems += [ln for ln in p.stdout.splitlines() if ln.strip()][:30]
        except subprocess.TimeoutExpired:
            tool = "compile"                     # the linter is a bonus: never wait for it
    return {"ok": not problems, "tool": tool, "files": len(py), "problems": problems}


def _has_module(name: str) -> bool:
    import importlib.util
    return importlib.util.find_spec(name) is not None


def boundaries(root: str | Path, since: str, allowed: list[str], forbidden: list[str] | None = None) -> dict:
    """Did the executor stay inside the files it was given?"""
    changed = [f for f in gitx.changed_files(root, since) if not f.startswith(".project/")]
    for ln in gitx.git(root, "status", "--porcelain", "-uall", check=False).splitlines():
        # "XY path"; the very first line may have lost its leading space (the output is stripped)
        m = re.match(r"^(?:[ MADRCUT?!]{2}|[MADRCUT?!]) (.+)$", ln)
        if not m:
            continue
        f = m.group(1).split(" -> ")[-1].strip().strip('"')
        if not f.startswith(".project/"):
            changed.append(f)
    changed = sorted(set(changed))

    def hit(f: str, pats: list[str]) -> bool:
        f = f.replace("\\", "/")
        return any(f == p.replace("\\", "/") or f.startswith(p.replace("\\", "/").rstrip("/") + "/")
                   or Path(f).match(p) for p in pats)

    outside = [f for f in changed if allowed and not hit(f, allowed) and not _is_test(f)]
    touched_forbidden = [f for f in changed if forbidden and hit(f, forbidden)]
    return {"ok": not outside and not touched_forbidden, "changed": changed, "outside": outside,
            "forbidden": touched_forbidden}


def _is_test(f: str) -> bool:
    n = Path(f).name
    return n.startswith("test_") or n.endswith("_test.py") or "/tests/" in "/" + f.replace("\\", "/")


def tests_present(changed: list[str]) -> dict:
    """New code comes with tests: flag source files changed without any test file in the same change."""
    src = [f for f in changed if f.endswith(".py") and not _is_test(f) and not f.startswith(".project/")]
    tests = [f for f in changed if _is_test(f)]
    return {"ok": not src or bool(tests), "sources": len(src), "tests": len(tests)}


def memory_freshness(root: str | Path) -> list[dict]:
    """Memory files whose code changed after the file was last updated."""
    stale = []
    pd = paths.project_dir(Path(root))
    for sub in ("modules", "servers", "knowledge"):
        for f in sorted((pd / sub).glob("*.md")):
            try:
                first = f.read_text(encoding="utf-8").splitlines()[0]
            except (OSError, IndexError):
                continue
            m = re.match(r"Updated:\s*(\d{4}-\d{2}-\d{2})\s*\|\s*Describes:\s*(.+)", first)
            if not m:
                continue
            for p in [x.strip(" `") for x in re.split(r"[,;]", m.group(2)) if x.strip()]:
                if not (Path(root) / p).exists():
                    continue
                d = gitx.last_change(root, p)
                if d and d > m.group(1):
                    stale.append({"file": f"{sub}/{f.name}", "updated": m.group(1), "code_changed": d, "path": p})
                    break
    return stale
