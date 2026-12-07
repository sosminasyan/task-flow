"""Bare git mirror maintained with a non-forcing fetch; rewritten refs preserved under refs/rewritten/."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import uuid

from .util import stamp, utc_now
from .winutil import CREATE_NO_WINDOW, safe_open_read

DEFAULT_GIT = r"C:\Program Files\Git\cmd\git.exe"
_REF_RE = re.compile(r"[A-Za-z0-9._/\-]+\Z")
_SHA_RE = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?\Z")


def find_git(configured: str | None = None) -> str | None:
    for cand in (configured, DEFAULT_GIT):
        if cand and os.path.isfile(cand):
            return cand
    return shutil.which("git")


def _env() -> dict:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(LC_ALL="C", LANG="C", LANGUAGE="C", GIT_TERMINAL_PROMPT="0")
    return env


def run_git(git: str, args: list[str], timeout: int = 6 * 3600) -> subprocess.CompletedProcess:
    return subprocess.run([git, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env=_env(), timeout=timeout, stdin=subprocess.DEVNULL,
                          creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0)


def _m(git: str, mirror: str, *args: str) -> subprocess.CompletedProcess:
    return run_git(git, ["--git-dir", mirror, *args])


def ensure_mirror(git: str, mirror: str) -> None:
    if not os.path.isdir(mirror):
        r = run_git(git, ["init", "--bare", "-q", mirror])
        if r.returncode != 0:
            raise RuntimeError(f"git init failed: {r.stderr.strip()[:300]}")
    for k, v in (("receive.denyDeletes", "true"), ("receive.denyNonFastForwards", "true"), ("gc.auto", "0")):
        _m(git, mirror, "config", k, v)


def _fetch_args(mirror: str, source: str, refspecs: list[str]) -> list[str]:
    # -c on the command line propagates to the local upload-pack and beats repo config.
    return ["-c", "safe.directory=*", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=NUL",
            "--git-dir", mirror, "fetch", "--quiet", "--no-auto-gc", source, *refspecs]


def _rev(git: str, mirror: str, ref: str) -> str | None:
    r = _m(git, mirror, "rev-parse", "--verify", "-q", ref)
    out = r.stdout.strip()
    return out if r.returncode == 0 and out else None


def _is_ancestor(git: str, mirror: str, old: str, new: str) -> bool:
    return _m(git, mirror, "merge-base", "--is-ancestor", old, new).returncode == 0


def _refs(git: str, mirror: str, prefix: str) -> dict[str, str]:
    r = _m(git, mirror, "for-each-ref", "--format=%(objectname) %(refname)", prefix)
    out = {}
    for line in r.stdout.splitlines():
        if " " in line:
            sha, name = line.split(" ", 1)
            out[name] = sha
    return out


def _set_head(git: str, mirror: str, head_ref: str | None) -> None:
    """Point the mirror's HEAD at the project's current branch so that `git clone` checks it out."""
    if head_ref and _rev(git, mirror, head_ref):
        _m(git, mirror, "symbolic-ref", "HEAD", head_ref)


def sync(git: str, root: str, mirror: str, now=None, head_ref: str | None = None) -> dict:
    """Fetch project history into mirror. Returns {"status": "ok"|"error: ...", "rewritten": [...]}."""
    now = now or utc_now()
    ensure_mirror(git, mirror)
    r = run_git(git, _fetch_args(mirror, root, ["refs/heads/*:refs/heads/*", "refs/tags/*:refs/tags/*"]))
    if r.returncode == 0:
        _set_head(git, mirror, head_ref)
        return {"status": "ok", "rewritten": []}
    # Some refs were rejected (non-fast-forward / tag clobber) or fetch failed: inspect via staging refs.
    stage = f"refs/tfguard-staging/{uuid.uuid4().hex[:8]}"
    r2 = run_git(git, _fetch_args(mirror, root, [f"+refs/heads/*:{stage}/heads/*", f"+refs/tags/*:{stage}/tags/*"]))
    staged = _refs(git, mirror, stage)
    rewritten = []
    try:
        if r2.returncode != 0:
            msg = (r2.stderr or r.stderr).strip().splitlines()
            return {"status": "error: " + (msg[-1] if msg else f"git rc={r2.returncode}")[:300], "rewritten": []}
        ts = stamp(now)
        existing_rw = _refs(git, mirror, "refs/rewritten")
        for sref, sha in staged.items():
            rel = sref[len(stage) + 1:]              # heads/x or tags/x
            target = "refs/" + rel
            cur = _rev(git, mirror, target)
            if cur == sha:
                continue
            if cur is None:
                _m(git, mirror, "update-ref", target, sha)
                continue
            if rel.startswith("heads/") and _is_ancestor(git, mirror, cur, sha):
                _m(git, mirror, "update-ref", target, sha, cur)
                continue
            # History rewritten: keep old ref untouched, store new tip under refs/rewritten/<ts>/<name>.
            short = rel[len("heads/"):] if rel.startswith("heads/") else rel
            prev = sorted(n for n in existing_rw if n.split("/", 3)[-1] == short)
            if prev:
                last = prev[-1]
                if existing_rw[last] == sha:
                    continue
                if rel.startswith("heads/") and _is_ancestor(git, mirror, existing_rw[last], sha):
                    _m(git, mirror, "update-ref", last, sha, existing_rw[last])
                    continue
            new_ref = f"refs/rewritten/{ts}/{short}"
            _m(git, mirror, "update-ref", new_ref, sha)
            existing_rw[new_ref] = sha
            rewritten.append(short)
        _set_head(git, mirror, head_ref)
        return {"status": "ok", "rewritten": rewritten}
    finally:
        for sref in staged:
            _m(git, mirror, "update-ref", "-d", sref)


def fetch_mirror_to_replica(git: str, src_mirror: str, dst_mirror: str) -> str:
    ensure_mirror(git, dst_mirror)
    r = run_git(git, _fetch_args(dst_mirror, src_mirror,
                                 ["refs/heads/*:refs/heads/*", "refs/tags/*:refs/tags/*",
                                  "refs/rewritten/*:refs/rewritten/*"]))
    return "ok" if r.returncode == 0 else "error: " + r.stderr.strip()[-300:]


# ---------------------------------------------------------------- HEAD without running git in the project
def _read_small(path: str, root_real: str) -> str | None:
    try:
        with safe_open_read(path, root_real) as f:
            return f.read(64 * 1024).decode("utf-8", "replace")
    except OSError:
        return None


def read_head_ref(root: str, root_real: str | None = None) -> str | None:
    """Symbolic HEAD of the project (e.g. refs/heads/main) or None if detached/unknown."""
    gitdir = os.path.join(root, ".git")
    if not os.path.isdir(gitdir):
        return None
    head = (_read_small(os.path.join(gitdir, "HEAD"), root_real or os.path.realpath(root)) or "").strip()
    if not head.startswith("ref:"):
        return None
    ref = head[4:].strip()
    if not _REF_RE.match(ref) or ".." in ref or not ref.startswith("refs/heads/"):
        return None
    return ref


def read_head(root: str, root_real: str | None = None) -> str | None:
    gitdir = os.path.join(root, ".git")
    if not os.path.isdir(gitdir):
        return None
    root_real = root_real or os.path.realpath(root)
    head = _read_small(os.path.join(gitdir, "HEAD"), root_real)
    if not head:
        return None
    head = head.strip()
    if _SHA_RE.match(head):
        return head
    ref = read_head_ref(root, root_real)
    if not ref:
        return None
    loose = _read_small(os.path.join(gitdir, *ref.split("/")), root_real)
    if loose and _SHA_RE.match(loose.strip()):
        return loose.strip()
    packed = _read_small(os.path.join(gitdir, "packed-refs"), root_real) or ""
    for line in packed.splitlines():
        parts = line.strip().split(" ")
        if len(parts) == 2 and parts[1] == ref and _SHA_RE.match(parts[0]):
            return parts[0]
    return None
