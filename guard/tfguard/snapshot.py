"""Snapshot creation: walk, incremental hashing, CAS storage, SQLite-consistent copies, manifests."""
from __future__ import annotations

import datetime as _dt
import fnmatch
import hashlib
import os
import re
import sqlite3
import time
import urllib.request
import uuid

from . import gitmirror
from .store import ObjectStore, entry_hashes
from .util import atomic_write_json, is_reparse, is_reparse_stat, iso, norm, read_json, stamp, utc_now
from .winutil import SID_ADMINS, SID_SYSTEM, file_identity, safe_open_read

KINDS = ("auto", "nightly", "pre-task", "manual")
DATA_KINDS = {"nightly", "manual"}
DEFAULT_EXCLUDED_DIRS = {".git", "node_modules", "venv", ".venv", "__pycache__", ".pytest_cache",
                         ".mypy_cache", ".ruff_cache", "dist", "build", ".next", "target"}
DEFAULT_FILE_GLOBS = ("*.pyc", "*.tmp", "thumbs.db")
ROOT_GLOBS = (".project/tf.db*",)
SQLITE_MAGIC = b"SQLite format 3\x00"
SQLITE_SIDECARS = ("-wal", "-shm", "-journal")
MANIFEST_RE = re.compile(r"^(\d{8}T\d{6}Z)-([a-z-]+)\.json$")


class SnapshotError(RuntimeError):
    pass


# ---------------------------------------------------------------- manifests
def snapshots_dir(backup_dir: str) -> str:
    return os.path.join(backup_dir, "snapshots")


def list_manifests(backup_dir: str) -> list[str]:
    d = snapshots_dir(backup_dir)
    if not os.path.isdir(d):
        return []
    ids = [n[:-5] for n in os.listdir(d) if MANIFEST_RE.match(n)]
    return sorted(ids)


def load_manifest(backup_dir: str, snap_id: str) -> dict:
    m = read_json(os.path.join(snapshots_dir(backup_dir), snap_id + ".json"))
    if not isinstance(m, dict):
        raise ValueError(f"bad manifest {snap_id}")
    return m


# ---------------------------------------------------------------- exclusions
def _clean_rel(p: str) -> str:
    p = p.replace("\\", "/").strip()
    while p.startswith("./"):
        p = p[2:]
    return p.strip("/") if not p.endswith("/") else p.lstrip("/")


class Excluder:
    def __init__(self, exclude=(), data=(), include_data: bool = False):
        self.exclude = [_clean_rel(p).lower() for p in (exclude or []) if p and p.strip()]
        self.data = [_clean_rel(p).rstrip("/").lower() for p in (data or []) if p and p.strip()]
        self.include_data = include_data

    def _is_data(self, rel_l: str) -> bool:
        return any(rel_l == d or rel_l.startswith(d + "/") for d in self.data)

    def _user(self, rel_l: str, name_l: str, is_dir: bool) -> bool:
        for p in self.exclude:
            if p.endswith("/"):
                if not is_dir:
                    continue
                core = p.rstrip("/")
            else:
                core = p
            target = rel_l if "/" in core else name_l
            if fnmatch.fnmatchcase(target, core):
                return True
        return False

    def dir_excluded(self, rel: str, name: str) -> bool:
        rel_l, name_l = rel.lower(), name.lower()
        if name_l in DEFAULT_EXCLUDED_DIRS:
            return True
        if not self.include_data and self._is_data(rel_l):
            return True
        return self._user(rel_l, name_l, True)

    def file_excluded(self, rel: str, name: str) -> bool:
        rel_l, name_l = rel.lower(), name.lower()
        if any(fnmatch.fnmatchcase(name_l, g) for g in DEFAULT_FILE_GLOBS):
            return True
        if any(fnmatch.fnmatchcase(rel_l, g) for g in ROOT_GLOBS):
            return True
        if not self.include_data and self._is_data(rel_l):
            return True
        return self._user(rel_l, name_l, False)


def walk(root: str, excluder: Excluder, skipped_links: list, errors: list):
    """Yield (rel, abs, stat) for regular files; never descends into reparse points."""
    stack = [("", root)]
    while stack:
        rel_dir, abs_dir = stack.pop()
        try:
            it = os.scandir(abs_dir)
        except OSError as e:
            errors.append({"path": rel_dir or ".", "error": f"directory is unreadable: {e.strerror or e}"})
            continue
        with it:
            for e in it:
                rel = f"{rel_dir}/{e.name}" if rel_dir else e.name
                try:
                    st = e.stat(follow_symlinks=False)
                except OSError as ex:
                    errors.append({"path": rel, "error": f"stat: {ex.strerror or ex}"})
                    continue
                if is_reparse_stat(st) or e.is_symlink():
                    skipped_links.append(rel)
                    continue
                if e.is_dir(follow_symlinks=False):
                    if not excluder.dir_excluded(rel, e.name):
                        stack.append((rel, e.path))
                elif e.is_file(follow_symlinks=False):
                    if not excluder.file_excluded(rel, e.name):
                        yield rel, e.path, st


# ---------------------------------------------------------------- storing
class _Writer:
    def __init__(self, store: ObjectStore, cfg: dict):
        self.store = store
        self.threshold = int(cfg.get("chunk_threshold") or 32 * 1024 * 1024)
        self.chunk = int(cfg.get("chunk_size") or 4 * 1024 * 1024)
        self.new_objects: list[str] = []
        self.new_bytes = 0

    def _put(self, data: bytes) -> str:
        h, new = self.store.put(data)
        if new:
            self.new_objects.append(h)
            self.new_bytes += len(data)
        return h

    def store_stream(self, f, prefix: bytes = b"") -> dict:
        """Returns {"size", "sha256"[, "chunks"]} from file-like f (prefix already consumed)."""
        data = prefix + f.read(self.threshold + 1 - len(prefix))
        if len(data) <= self.threshold:
            return {"size": len(data), "sha256": self._put(data)}
        whole = hashlib.sha256()
        chunks, size, buf = [], 0, data
        while True:
            while len(buf) >= self.chunk:
                piece, buf = buf[:self.chunk], buf[self.chunk:]
                whole.update(piece)
                size += len(piece)
                chunks.append(self._put(piece))
            more = f.read(self.chunk)
            if not more:
                break
            buf += more
        if buf:
            whole.update(buf)
            size += len(buf)
            chunks.append(self._put(buf))
        return {"size": size, "sha256": whole.hexdigest(), "chunks": chunks}


def _wal_sig(abs_path: str):
    try:
        st = os.lstat(abs_path + "-wal")
        return [st.st_size, st.st_mtime_ns]
    except OSError:
        return None


def _sqlite_backup_to_tmp(abs_path: str, root_real: str, tmp_dir: str) -> str:
    ident1 = file_identity(abs_path, root_real)
    tmp = os.path.join(tmp_dir, f".tmp-sqlite-{uuid.uuid4().hex}")
    uri = "file:" + urllib.request.pathname2url(abs_path) + "?mode=ro"
    src = sqlite3.connect(uri, uri=True, timeout=10)
    try:
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    if file_identity(abs_path, root_real) != ident1:
        _rm(tmp)
        raise OSError("file was replaced while being copied")
    return tmp


def _rm(path: str) -> None:
    for p in (path, path + "-journal", path + "-wal", path + "-shm"):
        try:
            os.remove(p)
        except OSError:
            pass


# ---------------------------------------------------------------- snapshot
def _cache_from(backup_dir: str, ids: list[str]) -> tuple[dict | None, dict]:
    """Latest manifest + merged cache of entries from the latest and latest data-including manifests."""
    prev, cache = None, {}
    if not ids:
        return None, cache
    try:
        prev = load_manifest(backup_dir, ids[-1])
    except (OSError, ValueError):
        prev = None
    for sid in reversed(ids):
        if sid.endswith(tuple(f"-{k}" for k in DATA_KINDS)):
            try:
                for rel, e in load_manifest(backup_dir, sid).get("files", {}).items():
                    cache.setdefault(rel, e)
            except (OSError, ValueError):
                pass
            break
    if prev:
        cache.update(prev.get("files", {}))
    return prev, cache


def _cache_hit(entry: dict | None, st, abs_path: str, store: ObjectStore) -> bool:
    if not entry:
        return False
    if entry.get("sqlite"):
        if entry.get("src_size") != st.st_size or entry.get("mtime_ns") != st.st_mtime_ns:
            return False
        if entry.get("wal") != _wal_sig(abs_path):
            return False
    elif entry.get("size") != st.st_size or entry.get("mtime_ns") != st.st_mtime_ns:
        return False
    return all(store.has(h) for h in entry_hashes(entry))


def new_snapshot_id(backup_dir: str, now: _dt.datetime, kind: str) -> str:
    t = now
    while True:
        sid = f"{stamp(t)}-{kind}"
        if not os.path.exists(os.path.join(snapshots_dir(backup_dir), sid + ".json")):
            return sid
        t = t + _dt.timedelta(seconds=1)


def take_snapshot(backup_dir: str, project: dict, kind: str, cfg: dict, *, git: str | None = None,
                  now=None, reason: str | None = None, heartbeat=None, owner_of=None, log=None,
                  on_file=None, sleep=time.sleep) -> dict:
    """Create a snapshot. Returns {"created", "id", "manifest", "rewritten", "no_git"}."""
    if kind not in KINDS:
        raise SnapshotError(f"unknown kind {kind}")
    t0 = time.monotonic()
    now = now or utc_now()
    root = os.path.abspath(project["path"])
    if not os.path.isdir(root):
        raise SnapshotError("project root is unavailable")
    if is_reparse(root):
        raise SnapshotError("project root became a link (reparse point)")
    root_real = os.path.realpath(root)
    if norm(root_real) != norm(root):
        raise SnapshotError("project path goes through a link")
    if is_reparse(backup_dir):
        raise SnapshotError("backup folder is a link")

    store = ObjectStore(backup_dir)
    os.makedirs(store.root, exist_ok=True)
    os.makedirs(snapshots_dir(backup_dir), exist_ok=True)
    ids = list_manifests(backup_dir)
    prev, cache = _cache_from(backup_dir, ids)

    # --- git mirror (history), before files
    git_info = {"head": None, "mirror": "none"}
    rewritten, no_git = [], False
    gpath = os.path.join(root, ".git")
    if os.path.lexists(gpath) and not is_reparse(gpath):
        git_info["head"] = gitmirror.read_head(root, root_real)
        if not git:
            no_git = True
        else:
            try:
                res = gitmirror.sync(git, root, os.path.join(backup_dir, "git-mirror.git"), now=now,
                                      head_ref=gitmirror.read_head_ref(root, root_real))
                git_info["mirror"] = res["status"]
                rewritten = res["rewritten"]
            except Exception as e:  # noqa: BLE001
                git_info["mirror"] = f"error: {e}"[:300]

    # --- files
    include_data = kind in DATA_KINDS
    excl = Excluder(project.get("exclude"), project.get("data"), include_data)
    errors, skipped = [], []
    files: dict[str, dict] = {}
    writer = _Writer(store, cfg)
    retries = max(1, int(cfg.get("read_retries", 3)))
    pause = float(cfg.get("read_retry_pause", 2.0))
    owner_sid = project.get("owner_sid")
    sqlite_ok: set[str] = set()
    total_bytes = 0
    entries = sorted(walk(root, excl, skipped, errors), key=lambda x: x[0])
    for n, (rel, abs_path, st) in enumerate(entries):
        rel_l = rel.lower()
        side = next((s for s in SQLITE_SIDECARS if rel_l.endswith(s)), None)
        if side and rel_l[: -len(side)] in sqlite_ok:
            continue  # consistent copy of the database already includes it
        if heartbeat and n % 200 == 0:
            heartbeat()
        old = cache.get(rel)
        if _cache_hit(old, st, abs_path, store):
            files[rel] = old
            if old.get("sqlite"):
                sqlite_ok.add(rel_l)
            total_bytes += old.get("size", 0)
            continue
        entry, last_err = None, None
        for attempt in range(retries):
            try:
                entry = _process_file(abs_path, root_real, st, writer, store.root, owner_sid, owner_of, errors, rel)
                break
            except OSError as e:
                last_err = e
                if attempt < retries - 1:
                    sleep(pause)
        if entry is None:
            if last_err is not None:
                errors.append({"path": rel, "error": _err_text(last_err)})
            continue
        if entry.get("sqlite"):
            sqlite_ok.add(rel_l)
        files[rel] = entry
        total_bytes += entry["size"]
        if on_file:
            on_file(rel)

    # --- verify new objects before the manifest
    for h in writer.new_objects:
        problem = store.verify(h)
        if problem:
            raise SnapshotError(f"verification of object {h[:12]} failed: {problem}")

    if prev is not None:
        same_files = {k: v.get("sha256") for k, v in prev.get("files", {}).items()} == \
                     {k: v["sha256"] for k, v in files.items()}
        if same_files and (prev.get("git") or {}).get("head") == git_info["head"]:
            return {"created": False, "id": prev.get("id"), "manifest": prev, "rewritten": rewritten,
                    "no_git": no_git, "errors": errors}

    sid = new_snapshot_id(backup_dir, now, kind)
    manifest = {
        "format": 1, "id": sid, "project_id": project["id"], "project_name": project.get("name"),
        "root": root, "created_utc": iso(now), "kind": kind, "complete": not errors,
        "reason": reason, "data": list(project.get("data") or []), "exclude": list(project.get("exclude") or []),
        "files": files, "errors": errors, "skipped_links": sorted(skipped), "git": git_info,
        "stats": {"files": len(files), "bytes": total_bytes, "new_objects": len(writer.new_objects),
                  "new_bytes": writer.new_bytes, "seconds": round(time.monotonic() - t0, 2)},
    }
    atomic_write_json(os.path.join(snapshots_dir(backup_dir), sid + ".json"), manifest)
    if log:
        log.info("snapshot %s project=%s files=%d new_objects=%d errors=%d", sid, project["id"],
                 len(files), len(writer.new_objects), len(errors))
    return {"created": True, "id": sid, "manifest": manifest, "rewritten": rewritten, "no_git": no_git,
            "errors": errors}


def _err_text(e: BaseException) -> str:
    s = getattr(e, "strerror", None) or str(e)
    return s[:200]


def _process_file(abs_path, root_real, st, writer: _Writer, tmp_dir, owner_sid, owner_of, errors, rel) -> dict | None:
    with safe_open_read(abs_path, root_real) as sf:
        if sf.nlink > 1 and owner_sid and owner_of:
            # Hard links may point at files the project owner cannot read: only accept own files.
            try:
                fo = owner_of(abs_path)
            except OSError:
                fo = None
            if fo not in (owner_sid, SID_ADMINS, SID_SYSTEM):
                errors.append({"path": rel, "error": "hard link to a foreign file skipped"})
                return None
        head = sf.read(16)
        if head == SQLITE_MAGIC:
            sqlite_candidate = True
        else:
            sqlite_candidate = False
            info = writer.store_stream(sf, head)
    if not sqlite_candidate:
        info["mtime_ns"] = st.st_mtime_ns
        return info
    # SQLite: consistent copy through the backup API
    wal = _wal_sig(abs_path)
    try:
        tmp = _sqlite_backup_to_tmp(abs_path, root_real, tmp_dir)
    except (sqlite3.Error, OSError) as e:
        errors.append({"path": rel, "error": f"sqlite backup failed, a plain copy was taken: {_err_text(e)}"})
        with safe_open_read(abs_path, root_real) as sf:
            info = writer.store_stream(sf)
        info["mtime_ns"] = st.st_mtime_ns
        return info
    try:
        with open(tmp, "rb") as f:
            info = writer.store_stream(f)
    finally:
        _rm(tmp)
    info.update(mtime_ns=st.st_mtime_ns, sqlite=True, src_size=st.st_size, wal=wal)
    return info
