import datetime as dt
import json
import os
import time

from tfguard import retention
from tfguard.store import ObjectStore
from tfguard.util import stamp

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 5, 12, 0, tzinfo=UTC)


def S(t, kind="auto", complete=True):
    return {"id": f"{stamp(t)}-{kind}", "created": t, "kind": kind, "complete": complete}


def test_select_keep_synthetic():
    snaps = []
    t = NOW - dt.timedelta(hours=23, minutes=50)
    while t <= NOW:                                       # every 15 min during the last 24 h
        snaps.append(S(t))
        t += dt.timedelta(minutes=15)
    pre = S(NOW - dt.timedelta(hours=2, minutes=7), "pre-task")
    snaps.append(pre)
    for d in range(1, 11):                                # older: two per day
        day = (NOW - dt.timedelta(days=d)).replace(hour=10)
        snaps.append(S(day))
        snaps.append(S(day.replace(hour=22)))
    keep = retention.select_keep(snaps, NOW, tz=UTC)
    recent = [s for s in snaps if NOW - s["created"] <= dt.timedelta(hours=24)]
    recent_auto = [s for s in recent if s["kind"] == "auto"]
    kept_recent_auto = [s for s in recent_auto if s["id"] in keep]
    hours = {s["created"].replace(minute=0) for s in recent_auto}
    # one per hour; the newest hour may hold two because the 2 latest complete are always kept
    assert len(kept_recent_auto) == len(hours) + 1
    per_hour = {}
    for s in kept_recent_auto:
        per_hour.setdefault(s["created"].replace(minute=0), []).append(s)
    assert [h for h, v in per_hour.items() if len(v) > 1] == [max(per_hour)]
    assert pre["id"] in keep                              # pre-task always kept within 24 h
    ids = lambda *ts: {S(t)["id"] for t in ts}           # noqa: E731
    yesterday = dt.datetime(2026, 12, 4, 23, 55, tzinfo=UTC)  # latest of Dec 4 (inside the 24 h window)
    day_before = dt.datetime(2026, 12, 3, 22, 0, tzinfo=UTC)
    four = dt.datetime(2026, 12, 1, 10, 0, tzinfo=UTC)    # age 4d2h, closest to 4 days
    seven = dt.datetime(2026, 11, 28, 10, 0, tzinfo=UTC)  # age 7d2h, closest to 7 days
    assert ids(yesterday, day_before, four, seven) <= keep
    for gone in (dt.datetime(2026, 11, 30, 22, 0, tzinfo=UTC), dt.datetime(2026, 11, 26, 10, 0, tzinfo=UTC),
                 dt.datetime(2026, 12, 2, 10, 0, tzinfo=UTC), dt.datetime(2026, 12, 4, 10, 0, tzinfo=UTC)):
        assert S(gone)["id"] not in keep


def test_keep_min_two_complete_and_skip_incomplete():
    old = [S(NOW - dt.timedelta(days=30 + i)) for i in range(4)]
    inc = S(NOW - dt.timedelta(days=20), complete=False)
    keep = retention.select_keep(old + [inc], NOW, tz=UTC)
    assert old[0]["id"] in keep and old[1]["id"] in keep
    assert old[2]["id"] not in keep and old[3]["id"] not in keep
    assert inc["id"] in keep                              # newest overall is always kept


def _manifest(bd, sid, files):
    os.makedirs(os.path.join(bd, "snapshots"), exist_ok=True)
    m = {"format": 1, "id": sid, "kind": sid.split("-", 1)[1], "complete": True, "files": files,
         "stats": {"files": len(files), "bytes": 0}}
    with open(os.path.join(bd, "snapshots", sid + ".json"), "w", encoding="utf-8") as f:
        json.dump(m, f)


def test_rotate_and_gc(tmp_path):
    bd = str(tmp_path / "X backups")
    store = ObjectStore(bd)
    ha, _ = store.put(b"a")
    hb1, _ = store.put(b"b1")
    hb2, _ = store.put(b"b2")
    hold, _ = store.put(b"old only")
    horphan_old, _ = store.put(b"orphan old")
    horphan_new, _ = store.put(b"orphan new")
    import hashlib
    whole = hashlib.sha256(b"b1b2").hexdigest()
    s_old = f"{stamp(NOW - dt.timedelta(days=40))}-auto"
    s1 = f"{stamp(NOW - dt.timedelta(days=30))}-auto"
    s2 = f"{stamp(NOW - dt.timedelta(hours=1))}-auto"
    _manifest(bd, s_old, {"o.txt": {"size": 8, "mtime_ns": 1, "sha256": hold}})
    _manifest(bd, s1, {"a.txt": {"size": 1, "mtime_ns": 1, "sha256": ha}})
    _manifest(bd, s2, {"a.txt": {"size": 1, "mtime_ns": 1, "sha256": ha},
                       "big": {"size": 4, "mtime_ns": 1, "sha256": whole, "chunks": [hb1, hb2]}})
    old_t = NOW.timestamp() - 3 * 86400
    for h in (ha, hb1, hb2, hold, horphan_old):
        os.utime(store.path(h), (old_t, old_t))
    removed = retention.rotate(bd, NOW, tz=UTC)
    assert removed == [s_old]
    n = retention.gc(bd, NOW)
    assert n == 2
    for h in (ha, hb1, hb2, horphan_new):
        assert store.has(h)
    assert not store.has(hold) and not store.has(horphan_old)
