"""Snapshot rotation and garbage collection of unreferenced objects."""
from __future__ import annotations

import datetime as _dt
import os

from .snapshot import MANIFEST_RE, list_manifests, load_manifest, snapshots_dir
from .store import ObjectStore, entry_hashes
from .util import parse_stamp

DAY = _dt.timedelta(days=1)
HOUR = _dt.timedelta(hours=1)
EXEMPT_FROM_HOURLY = {"pre-task", "manual", "nightly"}


def select_keep(snaps: list[dict], now: _dt.datetime, tz=None) -> set[str]:
    """snaps: [{"id", "created" (aware dt), "kind", "complete"}]. Returns ids to keep."""
    ordered = sorted(snaps, key=lambda s: (s["created"], s["id"]))
    complete = [s for s in ordered if s["complete"]]
    keep: set[str] = set()
    if ordered:
        keep.add(ordered[-1]["id"])                          # newest is the incremental base
    keep.update(s["id"] for s in complete[-2:])              # at least 2 latest complete
    # Safety addition: last 2 complete nightly snapshots (the only ones carrying `data`).
    keep.update(s["id"] for s in [s for s in complete if s["kind"] == "nightly"][-2:])

    # Last 24 h: everything, but at most one per hour (pre-task/manual/nightly are exempt).
    buckets: dict = {}
    for s in ordered:
        age = now - s["created"]
        if _dt.timedelta(0) <= age <= DAY or age < _dt.timedelta(0):
            if s["kind"] in EXEMPT_FROM_HOURLY:
                keep.add(s["id"])
            else:
                buckets[s["created"].replace(minute=0, second=0, microsecond=0)] = s["id"]
    keep.update(buckets.values())

    today = now.astimezone(tz).date()
    for back in (1, 2):                                      # yesterday, day before (local dates)
        day = today - _dt.timedelta(days=back)
        cands = [s for s in complete if s["created"].astimezone(tz).date() == day]
        if cands:
            keep.add(cands[-1]["id"])
    for target, lo, hi in ((4, 3, 5), (7, 6, 8)):           # ~4 days and ~7 days ago
        cands = [s for s in complete if lo * DAY <= now - s["created"] <= hi * DAY]
        if cands:
            best = min(cands, key=lambda s: abs((now - s["created"]) - target * DAY))
            keep.add(best["id"])
    return keep


def describe(backup_dir: str) -> list[dict]:
    out = []
    for sid in list_manifests(backup_dir):
        m = load_manifest(backup_dir, sid)       # raises on a broken manifest: caller aborts rotation
        out.append({"id": sid, "created": parse_stamp(sid), "kind": m.get("kind", sid.split("-", 1)[1]),
                    "complete": bool(m.get("complete")), "manifest": m})
    return out


def rotate(backup_dir: str, now: _dt.datetime, tz=None, log=None) -> list[str]:
    snaps = describe(backup_dir)
    keep = select_keep(snaps, now, tz)
    removed = []
    for s in snaps:
        if s["id"] not in keep:
            p = os.path.join(snapshots_dir(backup_dir), s["id"] + ".json")
            try:
                os.remove(p)
                removed.append(s["id"])
            except OSError as e:
                if log:
                    log.warning("cannot remove manifest %s: %s", p, e)
    if log and removed:
        log.info("rotation %s removed %d manifests", backup_dir, len(removed))
    return removed


def gc(backup_dir: str, now: _dt.datetime, min_age: _dt.timedelta = DAY, log=None) -> int:
    """Delete objects not referenced by any manifest and older than min_age. Returns count removed."""
    store = ObjectStore(backup_dir)
    referenced: set[str] = set()
    for s in describe(backup_dir):               # any unreadable manifest aborts GC (safe side)
        for e in s["manifest"].get("files", {}).values():
            referenced.update(entry_hashes(e))
    cutoff = now.timestamp() - min_age.total_seconds()
    removed = 0
    if not os.path.isdir(store.root):
        return 0
    for h in list(store.all_hashes()):
        if h in referenced:
            continue
        p = store.path(h)
        try:
            if os.lstat(p).st_mtime < cutoff:
                os.remove(p)
                removed += 1
        except OSError:
            pass
    # stale temporary files from interrupted writes
    for d, pred in ((store.root, lambda n: n.startswith(".tmp-")),
                    (snapshots_dir(backup_dir), lambda n: n.endswith(".tmp") and not MANIFEST_RE.match(n))):
        if not os.path.isdir(d):
            continue
        for n in os.listdir(d):
            p = os.path.join(d, n)
            try:
                if pred(n) and os.path.isfile(p) and os.lstat(p).st_mtime < cutoff:
                    os.remove(p)
            except OSError:
                pass
    if log and removed:
        log.info("gc %s removed %d objects", backup_dir, removed)
    return removed
