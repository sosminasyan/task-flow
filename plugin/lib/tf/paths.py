"""Where things live. Global state: ~/.taskflow (override: TASKFLOW_HOME). Project state: <root>/.project."""
from __future__ import annotations

import os
import uuid
from pathlib import Path

PROJECT_DIR = ".project"


def home() -> Path:
    p = Path(os.environ.get("TASKFLOW_HOME") or (Path.home() / ".taskflow"))
    p.mkdir(parents=True, exist_ok=True)
    return p


def global_db() -> Path:
    return home() / "tf.db"


def config_file() -> Path:
    return home() / "config.json"


def token_file() -> Path:
    return home() / "token"


def find_project_root(start: str | os.PathLike | None = None) -> Path | None:
    """Walk up from `start` to the nearest folder that has .project/."""
    cur = Path(start or os.getcwd()).resolve()
    for p in (cur, *cur.parents):
        if (p / PROJECT_DIR).is_dir():
            return p
    return None


def project_dir(root: Path) -> Path:
    return Path(root) / PROJECT_DIR


def project_db(root: Path) -> Path:
    return project_dir(root) / "tf.db"


def state_dir(root: Path) -> Path:
    d = project_dir(root) / "state"
    d.mkdir(parents=True, exist_ok=True)
    return d


def project_id(root: Path, create: bool = True) -> str | None:
    """Permanent project id, kept in .project/id (survives chats, renames, moves)."""
    f = project_dir(root) / "id"
    if f.exists():
        v = f.read_text(encoding="utf-8").strip()
        if v:
            return v
    if not create:
        return None
    v = uuid.uuid4().hex[:12]
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(v + "\n", encoding="utf-8")
    return v
