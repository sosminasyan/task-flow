"""A plain-text diary of what the plugin did, for the owner and for whoever debugs it.

One line per event: `06.12 00:31:07 | project | chat | event | what happened`.
Files: ~/.taskflow/logs/YYYY-MM-DD.log (two weeks are kept). Light on purpose: no database,
so it can be written from the fastest hook path and never fails the session.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

from . import paths

KEEP_DAYS = 14


def log_dir() -> Path:
    return paths.home() / "logs"


def write(event: str, text: str = "", project: str = "", session: str = "") -> None:
    try:
        d = log_dir()
        d.mkdir(parents=True, exist_ok=True)
        line = " | ".join([time.strftime("%d.%m %H:%M:%S"), (project or "-")[:28], (session or "-")[:8], event,
                           " ".join(str(text).split())[:600]])
        with open(d / (time.strftime("%Y-%m-%d") + ".log"), "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def prune() -> None:
    try:
        limit = time.time() - KEEP_DAYS * 86400
        for f in log_dir().glob("*.log"):
            if f.stat().st_mtime < limit:
                os.remove(f)
    except OSError:
        pass


def tail(lines: int = 80, project: str = "", session: str = "", grep: str = "", since: float = 0) -> list[str]:
    """The last lines, newest last; filters are plain substrings, `since` is a time stamp."""
    out: list[str] = []
    try:
        files = sorted(log_dir().glob("*.log"))[-3:]
    except OSError:
        return out
    for f in files:
        try:
            for ln in f.read_text(encoding="utf-8", errors="replace").splitlines():
                parts = ln.split(" | ", 4)
                if len(parts) < 5:
                    continue
                if project and project[:28].lower() not in parts[1].lower():
                    continue
                if session and not parts[2].startswith(session[:8]):
                    continue
                if grep and grep.lower() not in ln.lower():
                    continue
                if since:
                    try:
                        if time.mktime(time.strptime(f.stem + " " + parts[0][-8:], "%Y-%m-%d %H:%M:%S")) < since:
                            continue
                    except ValueError:
                        continue
                out.append(ln)
        except OSError:
            continue
    return out[-max(1, int(lines)):]
