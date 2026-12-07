"""Watches: read-only freshness checks of foreign backup folders."""
from __future__ import annotations

import datetime as _dt
import os

from .util import UTC, is_reparse_stat


def newest_mtime(path: str, depth: int = 2) -> float | None:
    """Newest mtime among path itself and entries down to `depth` levels (links not followed)."""
    try:
        best = os.lstat(path).st_mtime
    except OSError:
        return None
    stack = [(path, 0)]
    while stack:
        d, lvl = stack.pop()
        try:
            it = os.scandir(d)
        except OSError:
            continue
        with it:
            for e in it:
                try:
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                best = max(best, st.st_mtime)
                if lvl + 1 < depth and e.is_dir(follow_symlinks=False) and not is_reparse_stat(st):
                    stack.append((e.path, lvl + 1))
    return best


def check_watch(watch: dict, now: _dt.datetime, depth: int = 2) -> tuple[bool, str]:
    """Returns (stale, human text)."""
    name = watch.get("name") or watch.get("path")
    path = watch.get("path")
    max_age = float(watch.get("max_age_hours", 60))
    if not path or not os.path.isdir(path):
        return True, f"\"{name}\": folder unavailable ({path})"
    m = newest_mtime(path, depth)
    if m is None:
        return True, f"\"{name}\": could not read the folder ({path})"
    age_h = (now - _dt.datetime.fromtimestamp(m, UTC)).total_seconds() / 3600
    if age_h > max_age:
        return True, f"\"{name}\": the newest backup is {age_h:.0f} h old (threshold {max_age:.0f} h)"
    return False, f"\"{name}\": fresh ({age_h:.1f} h)"
