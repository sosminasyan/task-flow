"""Validation of incoming request files (the guard runs as SYSTEM: requests must not escalate)."""
from __future__ import annotations

import ntpath
import os
import re
from dataclasses import dataclass, field
from typing import Callable

from .util import is_drive_root, is_reparse, is_within, norm
from .winutil import SID_ADMINS

ID_RE = re.compile(r"[a-z0-9]{6,32}\Z")
BAD_NAME = set('\\/:*?"<>|')
ACTIONS = ("register", "snapshot")
SNAPSHOT_KINDS = ("pre-task", "manual")


class RequestError(Exception):
    """Rejection with a human-readable reason."""


@dataclass
class CheckContext:
    owner_of: Callable[[str], str | None]
    forbidden_roots: list[str] = field(default_factory=list)
    users_root: str | None = r"C:\Users"
    projects: dict = field(default_factory=dict)


def default_forbidden_roots(home: str, backup_root: str, extra=(), replicas=()) -> list[str]:
    roots = []
    for var in ("SystemRoot", "windir", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "ProgramData"):
        v = os.environ.get(var)
        if v:
            roots.append(v)
    roots += [home, backup_root, *extra, *replicas]
    seen, out = set(), []
    for r in roots:
        if r and norm(r) not in seen:
            seen.add(norm(r))
            out.append(r)
    return out


def _check_id(v) -> str:
    if not isinstance(v, str) or not ID_RE.match(v):
        raise RequestError("invalid id (must be 6-32 characters a-z, 0-9)")
    return v


def _check_name(v) -> str:
    if not isinstance(v, str) or not v.strip():
        raise RequestError("empty project name")
    v = v.strip()
    if any(c in BAD_NAME for c in v) or ".." in v or any(ord(c) < 32 for c in v):
        raise RequestError('name contains forbidden characters (\\ / : * ? " < > | ..)')
    if len(v) > 100 or v.endswith("."):
        raise RequestError("name is too long or ends with a dot")
    return v


def _check_rel_list(v, what: str) -> list[str]:
    if v is None:
        return []
    if not isinstance(v, list) or len(v) > 200:
        raise RequestError(f"field {what} must be a list (at most 200 items)")
    out = []
    for item in v:
        if not isinstance(item, str) or not item.strip() or len(item) > 260:
            raise RequestError(f"empty or too long item in {what}")
        s = item.strip()
        parts = re.split(r"[\\/]+", s)
        if (ntpath.isabs(s) or s.startswith(("/", "\\")) or ntpath.splitdrive(s)[0] or ":" in s
                or ".." in parts):
            raise RequestError(f"item of {what} points outside the project: {s}")
        out.append(s.replace("\\", "/"))
    return out


def check_project_path(path, requester_sid: str | None, ctx: CheckContext) -> str:
    if not isinstance(path, str) or not path.strip():
        raise RequestError("path is not specified")
    if path.startswith("\\\\") or not ntpath.isabs(path) or not ntpath.splitdrive(path)[0]:
        raise RequestError("path must be an absolute local path (X:\\...)")
    p = os.path.abspath(path)
    if not os.path.lexists(p):
        raise RequestError("path does not exist")
    if is_reparse(p):
        raise RequestError("path is a link (symlink/junction)")
    if not os.path.isdir(p):
        raise RequestError("path is not a directory")
    if norm(os.path.realpath(p)) != norm(p):
        raise RequestError("path goes through a link (symlink/junction)")
    if is_drive_root(p):
        raise RequestError("path cannot be a drive root")
    for root in ctx.forbidden_roots:
        if is_within(p, root) or is_within(root, p):
            raise RequestError(f"path is in a forbidden location ({root})")
    if ctx.users_root:
        if is_within(ctx.users_root, p):
            raise RequestError("path contains the user profiles directory")
        if is_within(p, ctx.users_root):
            rel = os.path.relpath(norm(p), norm(ctx.users_root))
            profile = os.path.join(ctx.users_root, rel.split(os.sep)[0])
            try:
                prof_owner = ctx.owner_of(profile)
            except OSError:
                prof_owner = None
            if not requester_sid or prof_owner != requester_sid:
                raise RequestError("path is in another user's profile")
    try:
        dir_owner = ctx.owner_of(p)
    except OSError as e:
        raise RequestError(f"could not determine the owner of path: {e}") from None
    if dir_owner != requester_sid and dir_owner != SID_ADMINS:
        raise RequestError("the directory owner does not match the request author")
    return p


def validate(req, requester_sid: str | None, ctx: CheckContext) -> dict:
    """Returns a normalized request dict or raises RequestError."""
    if not isinstance(req, dict):
        raise RequestError("request must be a JSON object")
    action = req.get("action")
    if action not in ACTIONS:
        raise RequestError(f"unknown action: {action!r}")
    pid = _check_id(req.get("id"))
    existing = ctx.projects.get(pid)
    if existing and existing.get("owner_sid") and requester_sid != existing.get("owner_sid"):
        raise RequestError("the project with this id belongs to another user")
    if action == "snapshot":
        if not existing:
            raise RequestError("no project is registered with this id")
        kind = req.get("kind", "manual")
        if kind not in SNAPSHOT_KINDS:
            raise RequestError(f"invalid snapshot kind: {kind!r}")
        reason = req.get("reason")
        if reason is not None and not isinstance(reason, str):
            raise RequestError("reason must be a string")
        return {"action": "snapshot", "id": pid, "kind": kind, "reason": (reason or "")[:500]}
    name = _check_name(req.get("name"))
    path = check_project_path(req.get("path"), requester_sid, ctx)
    for oid, other in ctx.projects.items():
        if oid != pid and other.get("path") and norm(other["path"]) == norm(path):
            raise RequestError(f"this path is already registered under id {oid}")
    data = _check_rel_list(req.get("data"), "data")
    exclude = _check_rel_list(req.get("exclude"), "exclude")
    interval = req.get("interval_min", 60)
    if isinstance(interval, bool) or not isinstance(interval, int) or not 5 <= interval <= 10080:
        raise RequestError("interval_min must be an integer from 5 to 10080")
    return {"action": "register", "id": pid, "name": name, "path": path, "data": data,
            "exclude": exclude, "interval_min": interval}
