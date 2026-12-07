import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

GUARD_DIR = Path(__file__).resolve().parent.parent
if str(GUARD_DIR) not in sys.path:
    sys.path.insert(0, str(GUARD_DIR))

from tfguard.service import Guard  # noqa: E402

SID = "S-1-5-21-1111-2222-3333-1001"
RESTORE_PY = GUARD_DIR / "restore.py"


def write(path: Path, data) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        data = data.encode("utf-8")
    path.write_bytes(data)
    return path


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    backups = tmp_path / "backups"
    proj = tmp_path / "proj"
    proj.mkdir()
    monkeypatch.setenv("TFGUARD_HOME", str(home))
    guards = []

    def make(**cfg):
        base = {"backup_root": str(backups), "set_acl": False, "nightly_hour": 99, "read_retry_pause": 0.01,
                "restore_py": str(RESTORE_PY), "users_root": str(tmp_path / "Users")}
        base.update(cfg)
        owner_of = base.pop("_owner_of", lambda p: SID)
        now = base.pop("_now", None)
        g = Guard(str(home), base, owner_of=owner_of, now=now, sleep=lambda s: None)
        guards.append(g)
        return g

    def register(g, **kw):
        p = {"id": "proj000001", "name": "Test Project", "path": str(proj), "owner_sid": SID}
        p.update(kw)
        g.register_direct(p)
        return g.load_projects()[p["id"]]

    def snap(g, kind="auto", pid="proj000001"):
        project = g.load_projects()[pid]
        return g.snapshot_project(project, kind)

    def restore(bd, *args):
        return subprocess.run([sys.executable, os.path.join(bd, "restore.py"), *args],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")

    ns = SimpleNamespace(tmp=tmp_path, home=home, backups=backups, proj=proj, make=make, register=register,
                         snap=snap, restore=restore)
    yield ns
    for g in guards:
        g.close()


def tree(root: Path) -> dict:
    out = {}
    for p in root.rglob("*"):
        if p.is_file():
            out[p.relative_to(root).as_posix()] = p.read_bytes()
    return out


def manifest_of(bd, sid):
    return json.loads((Path(bd) / "snapshots" / f"{sid}.json").read_text(encoding="utf-8"))


def make_junction(link: Path, target: Path) -> bool:
    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
    return r.returncode == 0 and link.exists()
