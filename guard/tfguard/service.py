"""The guard: request processing, scheduling, maintenance, health. One instance per state dir."""
from __future__ import annotations

import datetime as _dt
import json
import logging
import logging.handlers
import os
import shutil
import time
import uuid

from . import __version__, alerts, gitmirror, reqcheck, retention, watches
from .config import Paths, get_home, load_config
from .recovery import write_recovery
from .snapshot import SnapshotError, list_manifests, load_manifest, take_snapshot
from .util import (atomic_write_json, copy_file_atomic, is_reparse, iso, norm, parse_iso, read_json,
                   stamp, utc_now)
from . import winutil

MAX_REQUEST_BYTES = 64 * 1024


class Guard:
    def __init__(self, home: str | None = None, config: dict | None = None, *, owner_of=None, now=None,
                 acl=None, sleep=time.sleep):
        self.paths = Paths(home or get_home())
        self.paths.ensure()
        self.cfg = load_config(self.paths.home, config)
        self._now = now
        self.sleep = sleep
        self.owner_of = owner_of or winutil.get_owner_sid
        if acl is not None:
            self.acl = acl
        else:
            self.acl = winutil.secure_backup_dir if self.cfg["set_acl"] else None
        self.git = gitmirror.find_git(self.cfg.get("git_exe"))
        self.pending: list[dict] = []
        self.started = self.now()
        self.last_maintenance = None
        self.last_watches = None
        self.recent_errors: list[str] = []
        self.busy = None
        self._last_heartbeat = 0.0
        self.log = self._make_logger()

    # ------------------------------------------------------------ basics
    def now(self) -> _dt.datetime:
        return self._now() if self._now else utc_now()

    def _make_logger(self) -> logging.Logger:
        log = logging.getLogger(f"tfguard.{norm(self.paths.home)}")
        log.setLevel(logging.INFO)
        log.propagate = False
        if not log.handlers:
            h = logging.handlers.RotatingFileHandler(self.paths.log_file, maxBytes=2 * 1024 * 1024,
                                                     backupCount=5, encoding="utf-8")
            h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            log.addHandler(h)
        return log

    def close(self) -> None:
        for h in list(self.log.handlers):
            h.close()
            self.log.removeHandler(h)

    def _error(self, text: str) -> None:
        self.log.error(text)
        self.recent_errors = (self.recent_errors + [f"{iso(self.now())} {text}"])[-20:]

    def alert(self, code, text, level="warn", project=None, key=None):
        self.log.warning("alert %s %s: %s", code, project or key or "", text)
        return alerts.raise_alert(self.paths.alerts, code, text, level, project=project, key=key, now=self.now())

    def resolve(self, code, project=None, key=None):
        return alerts.resolve_alert(self.paths.alerts, code, project=project, key=key, now=self.now())

    # ------------------------------------------------------------ registry & status
    def load_projects(self) -> dict:
        data = read_json(self.paths.projects, {}) or {}
        return data.get("projects", {}) if isinstance(data, dict) else {}

    def save_projects(self, projects: dict) -> None:
        atomic_write_json(self.paths.projects, {"format": 1, "projects": projects})

    def load_status(self, pid: str) -> dict:
        return read_json(self.paths.project_status(pid), {}) or {}

    def save_status(self, pid: str, st: dict) -> None:
        atomic_write_json(self.paths.project_status(pid), st)

    def check_context(self, projects: dict) -> reqcheck.CheckContext:
        roots = reqcheck.default_forbidden_roots(self.paths.home, self.cfg["backup_root"],
                                                 self.cfg.get("forbidden_roots", []), self.cfg.get("replicas", []))
        return reqcheck.CheckContext(owner_of=self.owner_of, forbidden_roots=roots,
                                     users_root=self.cfg.get("users_root"), projects=projects)

    # ------------------------------------------------------------ requests
    def process_requests(self) -> int:
        rq = self.paths.requests
        names = sorted(n for n in os.listdir(rq) if n.lower().endswith(".json"))
        handled = 0
        for name in names[: int(self.cfg.get("max_requests_per_tick", 50))]:
            full = os.path.join(rq, name)
            try:
                self._handle_request(full, name)
                handled += 1
            except Exception as e:  # noqa: BLE001
                self._error(f"request {name}: {e!r}")
        return handled

    def _move(self, full: str, dest_dir: str, name: str) -> str:
        dest = os.path.join(dest_dir, f"{stamp(self.now())}-{uuid.uuid4().hex[:6]}-{name}")
        os.replace(full, dest)
        return dest

    def _reject(self, full: str, name: str, reason: str) -> None:
        dest = self._move(full, self.paths.rejected, name)
        atomic_write_json(dest + ".reason.json", {"file": name, "reason": reason, "utc": iso(self.now())})
        self.log.warning("request %s rejected: %s", name, reason)
        self.alert("request-rejected", f"Request {name} rejected: {reason}")

    def _handle_request(self, full: str, name: str) -> None:
        st = os.lstat(full)
        if is_reparse(full):
            return self._reject(full, name, "request file is a link")
        if not os.path.isfile(full):
            return
        if st.st_size > MAX_REQUEST_BYTES:
            return self._reject(full, name, "request file is too large")
        try:
            requester = self.owner_of(full)
        except OSError as e:
            return self._reject(full, name, f"could not determine the request owner: {e}")
        try:
            with winutil.safe_open_read(full) as f:
                if f.nlink > 1:
                    return self._reject(full, name, "request file has hard links")
                raw = f.read(MAX_REQUEST_BYTES + 1)
        except PermissionError:
            return  # still being written; try next tick
        try:
            req = json.loads(raw.decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError):
            return self._reject(full, name, "invalid JSON")
        projects = self.load_projects()
        try:
            norm_req = reqcheck.validate(req, requester, self.check_context(projects))
        except reqcheck.RequestError as e:
            return self._reject(full, name, str(e))
        if norm_req["action"] == "register":
            self._apply_register(norm_req, requester, projects)
        else:
            self.pending.append(norm_req)
        self._move(full, self.paths.done, name)
        self.log.info("request %s accepted: %s %s", name, norm_req["action"], norm_req["id"])

    def _apply_register(self, r: dict, requester: str | None, projects: dict) -> dict:
        now = iso(self.now())
        cur = dict(projects.get(r["id"]) or {})
        cur.update(id=r["id"], name=r["name"], path=r["path"], data=r["data"], exclude=r["exclude"],
                   interval_min=r["interval_min"], updated_utc=now)
        cur.setdefault("registered_utc", now)
        if requester and not cur.get("owner_sid"):
            cur["owner_sid"] = requester
        projects[r["id"]] = cur
        self.save_projects(projects)
        return cur

    def register_direct(self, project: dict) -> dict:
        """Admin/selftest helper bypassing request files (no ownership checks)."""
        projects = self.load_projects()
        r = {"id": project["id"], "name": project["name"], "path": os.path.abspath(project["path"]),
             "data": project.get("data", []), "exclude": project.get("exclude", []),
             "interval_min": project.get("interval_min", self.cfg["default_interval_min"])}
        return self._apply_register(r, project.get("owner_sid"), projects)

    # ------------------------------------------------------------ backup dir
    def ensure_backup_dir(self, project: dict, projects: dict | None = None) -> str:
        root = self.cfg["backup_root"]
        if not os.path.isdir(root):
            os.makedirs(root, exist_ok=True)
        if is_reparse(root) or norm(os.path.realpath(root)) != norm(root):
            raise SnapshotError(f"backup_root is a link or goes through one: {root}")
        bd = project.get("backup_dir")
        if bd and self._is_ours(bd, project["id"]):
            return bd
        for cand in (f"{project['name']} backups", f"{project['name']} ({project['id']}) backups"):
            d = os.path.join(root, cand)
            if not os.path.lexists(d):
                os.mkdir(d)
                if self.acl:
                    self.acl(d, project.get("owner_sid"))
                atomic_write_json(os.path.join(d, "project.json"), self._project_card(project))
                break
            if self._is_ours(d, project["id"]):
                break
        else:
            raise SnapshotError("could not choose a backup folder: the names are taken by foreign folders")
        projects = projects if projects is not None else self.load_projects()
        if project["id"] in projects:
            projects[project["id"]]["backup_dir"] = d
            self.save_projects(projects)
        project["backup_dir"] = d
        return d

    def _project_card(self, p: dict) -> dict:
        return {"id": p["id"], "name": p["name"], "source_path": p["path"],
                "registered_utc": p.get("registered_utc"), "guard": "TaskFlow Guard"}

    def _is_ours(self, d: str, pid: str) -> bool:
        try:
            if not os.path.isdir(d) or is_reparse(d):
                return False
            card = read_json(os.path.join(d, "project.json"))
            if not isinstance(card, dict) or card.get("id") != pid:
                return False
            if self.cfg["set_acl"]:
                return self.owner_of(d) in (winutil.SID_ADMINS, winutil.SID_SYSTEM)
            return True
        except (OSError, ValueError):
            return False

    # ------------------------------------------------------------ snapshots
    def heartbeat(self) -> None:
        if time.monotonic() - self._last_heartbeat >= 30:
            self.write_health()

    def snapshot_project(self, project: dict, kind: str, reason: str | None = None) -> dict:
        pid = project["id"]
        st = self.load_status(pid)
        st.update(id=pid, name=project["name"], path=project["path"])
        self.busy = f"snapshot {project['name']} ({kind})"
        try:
            bd = self.ensure_backup_dir(project)
            st["backup_dir"] = bd
            res = take_snapshot(bd, project, kind, self.cfg, git=self.git, now=self.now(), reason=reason,
                                heartbeat=self.heartbeat, owner_of=self.owner_of, log=self.log, sleep=self.sleep)
        except Exception as e:  # noqa: BLE001
            st["last_check_utc"] = iso(self.now())
            st["last_error"] = f"{iso(self.now())} {e}"[:500]
            self.save_status(pid, st)
            self._error(f"snapshot {pid}: {e!r}")
            self.alert("snapshot-failed", f"Snapshot of project \"{project['name']}\" failed: {e}", "error", project=pid)
            return {"created": False, "error": str(e)}
        finally:
            self.busy = None
        self.resolve("snapshot-failed", project=pid)
        st["last_check_utc"] = iso(self.now())
        st.pop("last_error", None)
        m = res["manifest"]
        st["last_snapshot"] = {"id": m["id"], "kind": m["kind"], "complete": m["complete"],
                               "created_utc": m["created_utc"], "files": m["stats"]["files"],
                               "bytes": m["stats"]["bytes"]}
        self._track_unreadable(project, st, res.get("errors", []))
        if res.get("no_git"):
            self.alert("no-git", "git not found: project history is not mirrored", project=pid)
        elif m.get("git", {}).get("mirror", "none") == "ok":
            self.resolve("no-git", project=pid)
        if res.get("rewritten"):
            self.alert("history-rewritten",
                       f"Git history was rewritten in project \"{project['name']}\" ({', '.join(res['rewritten'])}). "
                       f"The old version is kept, the new one is in refs/rewritten/.", project=pid)
        if str(m.get("git", {}).get("mirror", "")).startswith("error"):
            self._error(f"git mirror {pid}: {m['git']['mirror']}")
        self.save_status(pid, st)
        if res["created"] or not os.path.exists(os.path.join(bd, "RECOVERY.md")):
            self.refresh_docs(project, bd)
        if res["created"]:
            self.replicate(project, bd)
        return res

    def _track_unreadable(self, project: dict, st: dict, errors: list) -> None:
        counts = st.get("unreadable", {})
        failed = {e["path"] for e in errors}
        counts = {p: counts.get(p, 0) + 1 for p in failed}
        st["unreadable"] = counts
        bad = sorted(p for p, c in counts.items() if c >= 3)
        if bad:
            self.alert("file-unreadable", f"In project \"{project['name']}\" these files were unreadable in 3 snapshots in a row: "
                       + ", ".join(bad[:10]), project=project["id"])
        else:
            self.resolve("file-unreadable", project=project["id"])

    def snapshot_summaries(self, bd: str) -> list[dict]:
        out = []
        for sid in list_manifests(bd):
            try:
                m = load_manifest(bd, sid)
            except (OSError, ValueError):
                continue
            out.append({"id": sid, "kind": m.get("kind"), "complete": m.get("complete"),
                        "files": m.get("stats", {}).get("files", 0), "bytes": m.get("stats", {}).get("bytes", 0)})
        return out

    def refresh_docs(self, project: dict, bd: str) -> None:
        try:
            write_recovery(project, bd, self.snapshot_summaries(bd), now=self.now())
            src = self.cfg.get("restore_py") or os.path.join(os.path.dirname(os.path.dirname(
                os.path.abspath(__file__))), "restore.py")
            if os.path.isfile(src):
                copy_file_atomic(src, os.path.join(bd, "restore.py"))
            else:
                self.log.warning("restore.py not found at %s", src)
        except Exception as e:  # noqa: BLE001
            self._error(f"docs {project['id']}: {e!r}")

    # ------------------------------------------------------------ replicas
    def replicate(self, project: dict, bd: str) -> None:
        for rep in self.cfg.get("replicas", []):
            key = f"{project['id']}-{rep}"
            st_path = os.path.join(self.paths.status, "replicas.json")
            state = read_json(st_path, {}) or {}
            try:
                if not os.path.isdir(rep) or is_reparse(rep):
                    since = state.get(key) or iso(self.now())
                    state[key] = since
                    atomic_write_json(st_path, state)
                    if self.now() - parse_iso(since) > _dt.timedelta(days=self.cfg["replica_missing_alert_days"]):
                        self.alert("replica-missing", f"Replica {rep} unavailable since {since}", key=key)
                    continue
                if state.pop(key, None):
                    atomic_write_json(st_path, state)
                self.resolve("replica-missing", key=key)
                self._copy_to_replica(bd, os.path.join(rep, os.path.basename(bd)), project)
            except Exception as e:  # noqa: BLE001
                self._error(f"replica {rep} for {project['id']}: {e!r}")

    def _copy_to_replica(self, bd: str, dst: str, project: dict) -> None:
        if os.path.lexists(dst) and is_reparse(dst):
            raise OSError(f"replica target is a reparse point: {dst}")
        new_dir = not os.path.exists(dst)
        os.makedirs(dst, exist_ok=True)
        if new_dir and self.acl:
            self.acl(dst, project.get("owner_sid"))
        for sub in ("objects", "snapshots"):
            src_root = os.path.join(bd, sub)
            if not os.path.isdir(src_root):
                continue
            for dirpath, dirnames, filenames in os.walk(src_root):
                rel = os.path.relpath(dirpath, bd)
                for n in filenames:
                    if n.startswith("."):
                        continue
                    target = os.path.join(dst, rel, n)
                    if not os.path.exists(target):
                        copy_file_atomic(os.path.join(dirpath, n), target)
        for n in ("RECOVERY.md", "restore.py", "project.json"):
            if os.path.isfile(os.path.join(bd, n)):
                copy_file_atomic(os.path.join(bd, n), os.path.join(dst, n))
        mirror = os.path.join(bd, "git-mirror.git")
        if self.git and os.path.isdir(mirror):
            gitmirror.fetch_mirror_to_replica(self.git, mirror, os.path.join(dst, "git-mirror.git"))

    # ------------------------------------------------------------ tick
    def _due(self, last_iso: str | None, minutes: float) -> bool:
        if not last_iso:
            return True
        try:
            return self.now() - parse_iso(last_iso) >= _dt.timedelta(minutes=minutes)
        except ValueError:
            return True

    def project_tick(self, project: dict) -> None:
        pid = project["id"]
        st = self.load_status(pid)
        root = project["path"]
        if not os.path.isdir(root):
            since = st.get("root_missing_since") or iso(self.now())
            st["root_missing_since"] = since
            self.save_status(pid, st)
            hours = (self.now() - parse_iso(since)).total_seconds() / 3600
            if hours >= self.cfg["root_missing_alert_hours"]:
                self.alert("root-missing", f"Project folder \"{project['name']}\" unavailable for {hours:.0f} h: {root}",
                           project=pid)
            self.pending = [r for r in self.pending if r["id"] != pid]
            return
        if st.pop("root_missing_since", None):
            self.save_status(pid, st)
        self.resolve("root-missing", project=pid)

        did = False
        for r in [r for r in self.pending if r["id"] == pid]:
            self.pending.remove(r)
            self.snapshot_project(project, r["kind"], r.get("reason"))
            did = True
        st = self.load_status(pid)
        local = self.now().astimezone()
        today = local.date().isoformat()
        if local.hour >= int(self.cfg["nightly_hour"]) and st.get("last_nightly_date") != today:
            st["last_nightly_date"] = today
            self.save_status(pid, st)
            self.snapshot_project(project, "nightly")
        elif not did and self._due(st.get("last_check_utc"),
                                   project.get("interval_min") or self.cfg["default_interval_min"]):
            self.snapshot_project(project, "auto")

    def tick(self) -> None:
        try:
            self.process_requests()
        except Exception as e:  # noqa: BLE001
            self._error(f"requests: {e!r}")
        projects = self.load_projects()
        for pid, project in projects.items():
            try:
                self.project_tick(project)
            except Exception as e:  # noqa: BLE001
                self._error(f"project {pid}: {e!r}")
        self.pending = [r for r in self.pending if r["id"] in projects]
        if self._due(self.last_maintenance, self.cfg["maintenance_minutes"]):
            self.maintenance()
            self.last_maintenance = iso(self.now())
        if self._due(self.last_watches, self.cfg["watch_minutes"]):
            self.check_watches()
            self.last_watches = iso(self.now())
        self.check_disk()
        self.write_health()

    def maintenance(self) -> None:
        for pid, project in self.load_projects().items():
            bd = project.get("backup_dir")
            if not bd or not os.path.isdir(bd):
                continue
            try:
                removed = retention.rotate(bd, self.now(), log=self.log)
                retention.gc(bd, self.now(), log=self.log)
                if removed:
                    self.refresh_docs(project, bd)
            except Exception as e:  # noqa: BLE001
                self._error(f"maintenance {pid}: {e!r}")

    def check_watches(self) -> None:
        for w in self.cfg.get("watches", []):
            if not isinstance(w, dict):
                continue
            key = w.get("name") or w.get("path") or "watch"
            try:
                stale, text = watches.check_watch(w, self.now(), int(self.cfg["watch_scan_depth"]))
            except Exception as e:  # noqa: BLE001
                stale, text = True, f"\"{key}\": check error {e}"
            if stale:
                self.alert("watch-stale", text, key=key)
            else:
                self.resolve("watch-stale", key=key)

    def check_disk(self) -> None:
        root = self.cfg["backup_root"]
        try:
            if not os.path.isdir(root):
                return
            du = shutil.disk_usage(root)
        except OSError:
            return
        low = du.free < self.cfg["disk_low_bytes"] or du.free * 100 < du.total * self.cfg["disk_low_percent"]
        if low:
            self.alert("disk-low", f"Low disk space on the backup disk {root}: {du.free / 1024 ** 3:.1f} GB free",
                       "error")
        else:
            self.resolve("disk-low")

    def write_health(self) -> None:
        self._last_heartbeat = time.monotonic()
        projects = []
        for pid, p in self.load_projects().items():
            st = self.load_status(pid)
            projects.append({"id": pid, "name": p.get("name"), "path": p.get("path"),
                             "backup_dir": p.get("backup_dir"), "last_snapshot": st.get("last_snapshot"),
                             "last_check_utc": st.get("last_check_utc"), "last_error": st.get("last_error"),
                             "root_missing_since": st.get("root_missing_since")})
        atomic_write_json(self.paths.health, {
            "version": __version__, "pid": os.getpid(), "started_utc": iso(self.started),
            "tick_utc": iso(self.now()), "busy": self.busy, "backup_root": self.cfg["backup_root"],
            "projects": projects, "errors": self.recent_errors[-20:],
            "alerts_active": len(alerts.list_alerts(self.paths.alerts, active_only=True)),
        })

    # ------------------------------------------------------------ loop
    def run(self, max_ticks: int | None = None) -> int:
        lock = winutil.InstanceLock(self.paths.lock)
        if not lock.acquire():
            self.log.info("another instance holds the lock; exiting")
            return 0
        try:
            winutil.set_background_priority()
            self.log.info("guard %s started pid=%d", __version__, os.getpid())
            n = 0
            while max_ticks is None or n < max_ticks:
                t0 = time.monotonic()
                try:
                    self.tick()
                except Exception as e:  # noqa: BLE001
                    self._error(f"tick: {e!r}")
                n += 1
                if max_ticks is not None and n >= max_ticks:
                    break
                self.sleep(max(1.0, float(self.cfg["tick_seconds"]) - (time.monotonic() - t0)))
            return 0
        finally:
            lock.release()
