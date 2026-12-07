"""Alerts: one JSON file per (code, subject); updated in place, resolved when the problem is gone."""
from __future__ import annotations

import os
import re

from .util import atomic_write_json, iso, read_json, utc_now

CODES = {
    "snapshot-failed", "file-unreadable", "history-rewritten", "root-missing", "no-git",
    "disk-low", "watch-stale", "request-rejected", "guard-restarted", "replica-missing",
}

_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")


def alert_file(alerts_dir: str, code: str, key: str | None = None) -> str:
    name = code if not key else f"{code}@{_SAFE.sub('_', key)[:60]}"
    return os.path.join(alerts_dir, name + ".json")


def raise_alert(alerts_dir: str, code: str, text: str, level: str = "warn", project: str | None = None,
                key: str | None = None, now=None) -> dict:
    now = now or utc_now()
    path = alert_file(alerts_dir, code, key if key is not None else project)
    cur = read_json(path) if os.path.exists(path) else None
    if cur and not cur.get("resolved"):
        cur.update(text=text, level=level, last_utc=iso(now), count=int(cur.get("count", 1)) + 1)
    else:
        cur = {"code": code, "level": level, "project": project, "text": text,
               "first_utc": iso(now), "last_utc": iso(now), "count": 1, "resolved": False}
    atomic_write_json(path, cur)
    return cur


def resolve_alert(alerts_dir: str, code: str, project: str | None = None, key: str | None = None, now=None) -> bool:
    path = alert_file(alerts_dir, code, key if key is not None else project)
    cur = read_json(path) if os.path.exists(path) else None
    if not cur or cur.get("resolved"):
        return False
    cur["resolved"] = True
    cur["resolved_utc"] = iso(now or utc_now())
    atomic_write_json(path, cur)
    return True


def list_alerts(alerts_dir: str, active_only: bool = False) -> list[dict]:
    out = []
    if not os.path.isdir(alerts_dir):
        return out
    for name in sorted(os.listdir(alerts_dir)):
        if not name.endswith(".json") or name.startswith("."):
            continue
        try:
            a = read_json(os.path.join(alerts_dir, name))
        except (OSError, ValueError):
            continue
        if isinstance(a, dict) and (not active_only or not a.get("resolved")):
            a["_file"] = name
            out.append(a)
    return out
