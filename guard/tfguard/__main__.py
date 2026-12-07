"""CLI: python -m tfguard run|tick|status|request|list|verify|remove|selftest|watchdog"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import uuid

from . import __version__, alerts, winutil
from .config import Paths, get_home, is_default_home, load_config
from .snapshot import list_manifests, load_manifest
from .store import ObjectStore, verify_manifest
from .util import human_size, local_str, parse_iso, parse_stamp, read_json, utc_now

KIND_LABEL = {"auto": "auto", "nightly": "nightly", "pre-task": "pre-task", "manual": "manual"}


def _projects(paths: Paths) -> dict:
    data = read_json(paths.projects, {}) or {}
    return data.get("projects", {}) if isinstance(data, dict) else {}


# ---------------------------------------------------------------- commands
def cmd_run(args) -> int:
    from .service import Guard
    return Guard().run()


def cmd_tick(args) -> int:
    from .service import Guard
    g = Guard()
    lock = winutil.InstanceLock(g.paths.lock)
    if not lock.acquire():
        print("The backup guard is already running (lock file is held) - a separate pass is not needed.")
        return 1
    try:
        g.tick()
        print("Pass completed.")
        return 0
    finally:
        lock.release()
        g.close()


def cmd_watchdog(args) -> int:
    from .watchdog import watchdog
    res = watchdog(get_home())
    print("The backup guard is running." if res == "ok" else "The backup guard was restarted.")
    return 0


def cmd_status(args) -> int:
    paths = Paths(get_home())
    health = read_json(paths.health, None)
    print(f"TaskFlow Guard backup guard {__version__}")
    print(f"State directory: {paths.home}")
    if not health:
        print("State: NO DATA - the backup guard has not run yet or cannot write health.json.")
    else:
        try:
            tick = parse_iso(health["tick_utc"])
            age = (utc_now() - tick).total_seconds() / 60
            ok = age <= 15
            print(f"Last report: {local_str(tick)} ({age:.0f} min ago) - "
                  + ("running" if ok else "NOT RUNNING (report is older than 15 minutes)"))
        except (KeyError, ValueError):
            print("State: health.json is corrupted")
        if health.get("busy"):
            print(f"Currently running: {health['busy']}")
        root = health.get("backup_root")
        if root and os.path.isdir(root):
            du = shutil.disk_usage(root)
            print(f"Backup folder: {root} ({human_size(du.free)} free)")
        elif root:
            print(f"Backup folder: {root} (unavailable)")
    projects = _projects(paths)
    print(f"\nProjects ({len(projects)}):")
    if not projects:
        print("  no registered projects")
    for pid, p in projects.items():
        st = read_json(paths.project_status(pid), {}) or {}
        print(f"  • {p.get('name')} [{pid}] - {p.get('path')}")
        ls = st.get("last_snapshot")
        if ls:
            print(f"    last snapshot: {local_str(parse_iso(ls['created_utc']))}, "
                  f"{KIND_LABEL.get(ls['kind'], ls['kind'])}, {'complete' if ls['complete'] else 'INCOMPLETE'}, "
                  f"{ls.get('files', 0)} files, {human_size(ls.get('bytes', 0))}")
        else:
            print("    no snapshots yet")
        if st.get("last_check_utc"):
            print(f"    last check: {local_str(parse_iso(st['last_check_utc']))}")
        if st.get("last_error"):
            print(f"    error: {st['last_error']}")
        if st.get("root_missing_since"):
            print(f"    project folder unavailable since {local_str(parse_iso(st['root_missing_since']))}")
        if p.get("backup_dir"):
            print(f"    backups: {p['backup_dir']}")
    act = alerts.list_alerts(paths.alerts, active_only=True)
    print(f"\nActive alerts ({len(act)}):")
    if not act:
        print("  none")
    for a in act:
        lvl = "ERROR" if a.get("level") == "error" else "warning"
        print(f"  [{lvl}] {a.get('code')}: {a.get('text')} (x{a.get('count', 1)}, "
              f"last seen {local_str(parse_iso(a['last_utc'])) if a.get('last_utc') else '-'})")
    if health and health.get("errors"):
        print("\nRecent log errors:")
        for e in health["errors"][-5:]:
            print(f"  {e}")
    return 0


def cmd_request(args) -> int:
    paths = Paths(get_home())
    src = args.json
    text = open(src, encoding="utf-8-sig").read() if os.path.isfile(src) else src
    try:
        obj = json.loads(text)
    except ValueError as e:
        print(f"Not valid JSON: {e}")
        return 2
    os.makedirs(paths.requests, exist_ok=True)
    name = f"req-{utc_now().strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:8]}"
    tmp = os.path.join(paths.requests, name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, os.path.join(paths.requests, name + ".json"))
    print(f"Request queued: {name}.json - the backup guard will process it within ~30 seconds.")
    return 0


def cmd_list(args) -> int:
    paths = Paths(get_home())
    projects = _projects(paths)
    if not projects:
        print("No registered projects.")
    for pid, p in projects.items():
        bd = p.get("backup_dir")
        ids = list_manifests(bd) if bd and os.path.isdir(bd) else []
        print(f"{p.get('name')} [{pid}]: {len(ids)} snapshot(s); {p.get('path')} -> {bd or '-'}")
        for sid in ids[-args.last:]:
            print(f"    {sid}  {local_str(parse_stamp(sid))}")
    return 0


def cmd_verify(args) -> int:
    paths = Paths(get_home())
    p = _projects(paths).get(args.id)
    if not p or not p.get("backup_dir"):
        print("Project not found or it has no backups yet.")
        return 2
    bd = p["backup_dir"]
    store, cache, bad = ObjectStore(bd), {}, 0
    ids = list_manifests(bd)
    for sid in ids:
        probs = verify_manifest(store, load_manifest(bd, sid), cache)
        print(f"{sid}: {'OK' if not probs else f'ERRORS: {len(probs)}'}")
        for pr in probs[:20]:
            print(f"    {pr}")
        bad += bool(probs)
    print(f"Snapshots checked: {len(ids)}, with errors: {bad}")
    return 1 if bad else 0


def cmd_remove(args) -> int:
    home = get_home()
    if is_default_home(home) and not winutil.is_admin():
        print("Removing a project is allowed only for an administrator (run as administrator).")
        return 3
    paths = Paths(home)
    data = read_json(paths.projects, {}) or {}
    projects = data.get("projects", {})
    if args.id not in projects:
        print("Project not found.")
        return 2
    p = projects.pop(args.id)
    from .util import atomic_write_json
    atomic_write_json(paths.projects, {"format": 1, "projects": projects})
    print(f"Project \"{p.get('name')}\" is no longer protected. Backups are kept: {p.get('backup_dir') or '-'}")
    return 0


# ---------------------------------------------------------------- selftest
def _write(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def cmd_selftest(args) -> int:
    from .service import Guard
    tmp = tempfile.mkdtemp(prefix="tfguard-selftest-")
    ok = True

    def check(cond: bool, text: str) -> None:
        nonlocal ok
        print(("  [OK]   " if cond else "  [FAIL] ") + text)
        ok = ok and cond

    g = None
    try:
        proj = os.path.join(tmp, "project")
        files = {
            "README.md": "# Selftest\n".encode("utf-8"),
            "src/app.py": b"print('hello')\n" * 100,
            "données/note-ü.txt": "ünïcödé text".encode("utf-8"),
            "bin/blob.bin": os.urandom(300_000),
            "empty.txt": b"",
        }
        for rel, data in files.items():
            _write(os.path.join(proj, *rel.split("/")), data)
        _write(os.path.join(proj, "node_modules", "x.js"), b"excluded")
        con = sqlite3.connect(os.path.join(proj, "db.sqlite3"))
        con.execute("create table t(x)")
        con.executemany("insert into t values (?)", [(i,) for i in range(1000)])
        con.commit()
        con.close()
        home = os.path.join(tmp, "home")
        g = Guard(home, {"backup_root": os.path.join(tmp, "backups"), "set_acl": False, "nightly_hour": 99,
                         "read_retry_pause": 0.1, "chunk_threshold": 200_000, "chunk_size": 64 * 1024},
                  owner_of=lambda p: "S-1-5-21-selftest")
        if g.git:
            gitc = ["-c", "user.name=selftest", "-c", "user.email=selftest@localhost", "-c", "init.defaultBranch=main"]
            for a in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "init"]):
                subprocess.run([g.git, *gitc, *a], cwd=proj, capture_output=True, check=False,
                               creationflags=winutil.CREATE_NO_WINDOW)
        project = g.register_direct({"id": "selftest01", "name": "Selftest", "path": proj})
        print("TaskFlow Guard selftest")
        res = g.snapshot_project(project, "manual")
        check(bool(res.get("created")), "snapshot created")
        bd = g.load_projects()["selftest01"]["backup_dir"]
        m = res.get("manifest") or {}
        check(m.get("complete") is True, "snapshot is complete")
        check("node_modules/x.js" not in m.get("files", {}), "node_modules excluded")
        check(bool(m.get("files", {}).get("bin/blob.bin", {}).get("chunks")), "large file split into chunks")
        check(bool(m.get("files", {}).get("db.sqlite3", {}).get("sqlite")), "SQLite captured via the backup API")
        if g.git:
            check(m.get("git", {}).get("mirror") == "ok", "git mirror updated")
        res2 = g.snapshot_project(project, "auto")
        check(res2.get("created") is False, "repeat snapshot without changes not created")
        check(os.path.isfile(os.path.join(bd, "RECOVERY.md")), "RECOVERY.md created")
        rp = os.path.join(bd, "restore.py")
        check(os.path.isfile(rp), "restore.py copied")
        out = os.path.join(tmp, "restored")
        r1 = subprocess.run([sys.executable, rp, "verify", "--snapshot", "all"], capture_output=True, text=True,
                            encoding="utf-8", errors="replace")
        check(r1.returncode == 0, "restore.py verify")
        r2 = subprocess.run([sys.executable, rp, "restore", "--snapshot", "latest", "--to", out],
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
        check(r2.returncode == 0, "restore.py restore")
        same = all(open(os.path.join(out, *rel.split("/")), "rb").read() == data
                   for rel, data in files.items() if os.path.exists(os.path.join(out, *rel.split("/"))))
        present = all(os.path.exists(os.path.join(out, *rel.split("/"))) for rel in files)
        check(same and present, "files restored byte-for-byte")
        try:
            c2 = sqlite3.connect(os.path.join(out, "db.sqlite3"))
            n = c2.execute("select count(*) from t").fetchone()[0]
            c2.close()
        except sqlite3.Error:
            n = -1
        check(n == 1000, "SQLite restored and readable")
        if g.git:
            r3 = subprocess.run([g.git, "clone", "-q", os.path.join(bd, "git-mirror.git"), os.path.join(tmp, "clone")],
                                capture_output=True, creationflags=winutil.CREATE_NO_WINDOW)
            check(r3.returncode == 0, "git clone from the mirror")
    except Exception as e:  # noqa: BLE001
        check(False, f"exception: {e!r}")
    finally:
        if g:
            g.close()
        if args.keep:
            print(f"Temporary files kept: {tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)
    print("Selftest passed." if ok else "Selftest FAILED.")
    return 0 if ok else 1


# ---------------------------------------------------------------- main
def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(prog="tfguard", description="TaskFlow Guard backup guard")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run", help="continuous loop").set_defaults(fn=cmd_run)
    sub.add_parser("tick", help="single pass").set_defaults(fn=cmd_tick)
    sub.add_parser("status", help="show state").set_defaults(fn=cmd_status)
    p = sub.add_parser("request", help="queue a request (JSON string or file)")
    p.add_argument("json")
    p.set_defaults(fn=cmd_request)
    p = sub.add_parser("list", help="projects and snapshots")
    p.add_argument("--last", type=int, default=5)
    p.set_defaults(fn=cmd_list)
    p = sub.add_parser("verify", help="verify all snapshots of a project")
    p.add_argument("id")
    p.set_defaults(fn=cmd_verify)
    p = sub.add_parser("remove", help="stop protecting a project (admin only; backups are kept)")
    p.add_argument("id")
    p.set_defaults(fn=cmd_remove)
    p = sub.add_parser("selftest", help="selftest in a temporary folder")
    p.add_argument("--keep", action="store_true")
    p.set_defaults(fn=cmd_selftest)
    sub.add_parser("watchdog", help="restart the backup guard if it hangs").set_defaults(fn=cmd_watchdog)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
