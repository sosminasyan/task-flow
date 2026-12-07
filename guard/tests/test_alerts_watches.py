import datetime as dt
import json
import os
import time

from conftest import write
from tfguard import alerts
from tfguard.watchdog import watchdog


def test_alert_one_per_code_and_resolve(tmp_path):
    d = str(tmp_path)
    alerts.raise_alert(d, "disk-low", "low disk space", "error")
    a = alerts.raise_alert(d, "disk-low", "even less disk space", "error")
    assert a["count"] == 2 and a["text"] == "even less disk space"
    assert os.listdir(d) == ["disk-low.json"]
    assert alerts.resolve_alert(d, "disk-low") is True
    data = json.loads((tmp_path / "disk-low.json").read_text(encoding="utf-8"))
    assert data["resolved"] is True
    assert alerts.resolve_alert(d, "disk-low") is False
    a = alerts.raise_alert(d, "disk-low", "again", "error")
    assert a["count"] == 1 and a["resolved"] is False
    alerts.raise_alert(d, "root-missing", "folder missing", project="p1")
    alerts.raise_alert(d, "root-missing", "folder missing", project="p2")
    assert len(alerts.list_alerts(d, active_only=True)) == 3
    assert {"code", "level", "project", "text", "first_utc", "last_utc", "count", "resolved"} <= set(a)


def test_watches(env):
    wdir = env.tmp / "Other App backups"
    old = write(wdir / "2026-11-01" / "dump.zip", "x")
    t = time.time() - 100 * 3600
    os.utime(old, (t, t))
    os.utime(wdir / "2026-11-01", (t, t))
    os.utime(wdir, (t, t))
    g = env.make(watches=[{"name": "Other App", "path": str(wdir), "max_age_hours": 60},
                          {"name": "Missing", "path": str(env.tmp / "nope"), "max_age_hours": 1}])
    before = sorted(os.listdir(wdir))
    g.check_watches()
    a = json.loads((env.home / "alerts" / "watch-stale@Other_App.json").read_text(encoding="utf-8"))
    assert not a["resolved"]
    assert (env.home / "alerts" / "watch-stale@Missing.json").exists()
    write(wdir / "2026-12-05" / "dump.zip", "y")
    g.check_watches()
    a = json.loads((env.home / "alerts" / "watch-stale@Other_App.json").read_text(encoding="utf-8"))
    assert a["resolved"]
    assert sorted(os.listdir(wdir)) == sorted(before + ["2026-12-05"])  # read-only


def test_root_missing_alert_after_24h(env):
    clock = [dt.datetime(2026, 12, 5, 12, 0, tzinfo=dt.timezone.utc)]
    g = env.make(_now=lambda: clock[0])
    env.register(g, path=str(env.tmp / "gone"))
    g.tick()
    f = env.home / "alerts" / "root-missing@proj000001.json"
    assert not f.exists()
    clock[0] += dt.timedelta(hours=25)
    g.tick()
    assert f.exists()
    (env.tmp / "gone").mkdir()
    g.tick()
    assert json.loads(f.read_text(encoding="utf-8"))["resolved"]


def test_watchdog_restarts_stale_guard(env):
    calls = []
    g = env.make()
    g.write_health()
    home = str(env.home)
    assert watchdog(home, restart=lambda: calls.append("r"), kill=lambda pid: calls.append(pid)) == "ok"
    t = time.time() - 30 * 60
    os.utime(env.home / "status" / "health.json", (t, t))
    assert watchdog(home, restart=lambda: calls.append("r"), kill=lambda pid: calls.append(pid)) == "restarted"
    assert calls == ["r"]                    # no lock held -> nothing to kill
    a = json.loads((env.home / "alerts" / "guard-restarted.json").read_text(encoding="utf-8"))
    assert not a["resolved"]
    g.write_health()
    watchdog(home, restart=lambda: None, kill=lambda pid: None)
    a = json.loads((env.home / "alerts" / "guard-restarted.json").read_text(encoding="utf-8"))
    assert a["resolved"]


def test_single_instance_lock(env):
    from tfguard.winutil import InstanceLock, lock_is_held, lock_pid
    p = str(env.home / "guard.lock")
    a = InstanceLock(p)
    assert a.acquire()
    assert not InstanceLock(p).acquire()
    assert lock_is_held(p) and lock_pid(p) == os.getpid()
    a.release()
    assert not lock_is_held(p)
