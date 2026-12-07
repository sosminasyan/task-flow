"""Client side of the backup guard. The plugin never writes backups itself:
it only drops a request file; the guard (a separate program) does the rest."""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path

from . import config


def _dirs(cfg: dict | None = None) -> tuple[Path, Path]:
    g = (cfg or config.load())["guard"]
    return Path(os.environ.get("TFGUARD_REQUESTS") or g["requests_dir"]), Path(os.environ.get("TFGUARD_STATUS") or g["status_dir"])


def installed(cfg: dict | None = None) -> bool:
    return _dirs(cfg)[0].is_dir()


def request(body: dict, cfg: dict | None = None) -> dict:
    req_dir, _ = _dirs(cfg)
    if not req_dir.is_dir():
        return {"ok": False, "reason": "Backup guard is not installed (no requests folder). Install: guard/install.ps1"}
    name = f"{time.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:8]}"
    tmp, final = req_dir / f"{name}.tmp", req_dir / f"{name}.json"
    try:
        tmp.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
        tmp.replace(final)
    except OSError as e:
        return {"ok": False, "reason": f"Could not place the request: {e}"}
    return {"ok": True, "request": final.name}


def register(project_id: str, name: str, path: str, data: list[str] | None = None, exclude: list[str] | None = None) -> dict:
    return request({"action": "register", "id": project_id, "name": name, "path": str(path),
                    "data": data or [], "exclude": exclude or []})


def snapshot(project_id: str, kind: str = "pre-task", reason: str = "") -> dict:
    return request({"action": "snapshot", "id": project_id, "kind": kind, "reason": reason})


def status(project_id: str | None = None, cfg: dict | None = None) -> dict:
    _, st = _dirs(cfg)
    out: dict = {"installed": st.is_dir()}
    for key, f in (("health", st / "health.json"), ("project", st / f"{project_id}.json" if project_id else None)):
        if f and f.exists():
            try:
                out[key] = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
    if "health" in out:
        try:
            out["alive"] = (time.time() - (st / "health.json").stat().st_mtime) < 900
        except OSError:
            out["alive"] = False
    return out
