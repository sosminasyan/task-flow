"""Watchdog: restart the guard if health.json went stale (run by its own scheduled task)."""
from __future__ import annotations

import os
import time

from . import alerts, winutil
from .config import TASK_NAME, Paths, load_config
from .util import local_str, read_json, utc_now


def _default_restart() -> bool:
    winutil.end_scheduled_task(TASK_NAME)
    time.sleep(2)
    return winutil.run_scheduled_task(TASK_NAME)


def watchdog(home: str, *, restart=None, kill=None, now=None, stale_minutes: float | None = None) -> str:
    """Returns "ok" or "restarted"."""
    paths = Paths(home)
    paths.ensure()
    cfg = load_config(home)
    stale_minutes = stale_minutes if stale_minutes is not None else float(cfg["watchdog_stale_minutes"])
    restart = restart or _default_restart
    kill = kill or winutil.kill_process
    now = now or utc_now()
    try:
        age_min = (now.timestamp() - os.path.getmtime(paths.health)) / 60
    except OSError:
        age_min = None
    if age_min is not None and age_min <= stale_minutes:
        alerts.resolve_alert(paths.alerts, "guard-restarted", now=now)
        return "ok"
    pid = None
    if winutil.lock_is_held(paths.lock):
        pid = winutil.lock_pid(paths.lock) or (read_json(paths.health, {}) or {}).get("pid")
        if pid:
            kill(int(pid))
    restart()
    when = "no data" if age_min is None else f"{age_min:.0f} min ago"
    alerts.raise_alert(paths.alerts, "guard-restarted",
                       f"The backup guard was not responding (last report: {when}) and was restarted at {local_str(now)}"
                       + (f", process PID {pid} was terminated" if pid else ""), "warn", now=now)
    return "restarted"
