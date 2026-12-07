"""State directory layout and configuration with defaults."""
from __future__ import annotations

import copy
import os

from .util import norm, read_json

DEFAULT_HOME = r"C:\ProgramData\TaskFlowGuard"
DEFAULT_BACKUP_ROOT = r"C:\TaskFlowBackups"
TASK_NAME = "TaskFlowGuard"
WATCHDOG_TASK_NAME = "TaskFlowGuard Watchdog"

DEFAULTS = {
    "backup_root": None,            # resolved in load_config
    "tick_seconds": 30,
    "default_interval_min": 60,
    "nightly_hour": 3,
    "watches": [],
    "replicas": [],
    "notifiers": [],
    "read_retries": 3,
    "read_retry_pause": 2.0,
    "chunk_threshold": 32 * 1024 * 1024,
    "chunk_size": 4 * 1024 * 1024,
    "git_exe": None,
    "users_root": r"C:\Users",
    "forbidden_roots": [],
    "set_acl": None,                # None = auto (only with the default home)
    "root_missing_alert_hours": 24,
    "replica_missing_alert_days": 7,
    "disk_low_bytes": 5 * 1024 ** 3,
    "disk_low_percent": 5,
    "watch_scan_depth": 2,
    "watchdog_stale_minutes": 10,
    "maintenance_minutes": 60,
    "watch_minutes": 60,
    "max_requests_per_tick": 50,
    "restore_py": None,
}


def get_home() -> str:
    return os.environ.get("TFGUARD_HOME") or DEFAULT_HOME


def is_default_home(home: str) -> bool:
    return norm(home) == norm(DEFAULT_HOME)


class Paths:
    def __init__(self, home: str):
        self.home = os.path.abspath(home)
        self.config = os.path.join(self.home, "config.json")
        self.projects = os.path.join(self.home, "projects.json")
        self.requests = os.path.join(self.home, "requests")
        self.done = os.path.join(self.requests, "done")
        self.rejected = os.path.join(self.requests, "rejected")
        self.status = os.path.join(self.home, "status")
        self.health = os.path.join(self.status, "health.json")
        self.alerts = os.path.join(self.home, "alerts")
        self.logs = os.path.join(self.home, "logs")
        self.log_file = os.path.join(self.logs, "guard.log")
        self.lock = os.path.join(self.home, "guard.lock")

    def ensure(self) -> None:
        for d in (self.home, self.requests, self.done, self.rejected, self.status, self.alerts, self.logs):
            os.makedirs(d, exist_ok=True)

    def project_status(self, project_id: str) -> str:
        return os.path.join(self.status, f"{project_id}.json")


def load_config(home: str, overrides: dict | None = None) -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    data = read_json(os.path.join(home, "config.json"), {}) or {}
    if isinstance(data, dict):
        cfg.update({k: v for k, v in data.items() if v is not None or k not in cfg})
    if overrides:
        cfg.update(overrides)
    if not cfg.get("backup_root"):
        # Safety: a custom (test/dev) home never defaults to the real backup root.
        cfg["backup_root"] = DEFAULT_BACKUP_ROOT if is_default_home(home) else os.path.join(home, "backups")
    if cfg.get("set_acl") is None:
        cfg["set_acl"] = is_default_home(home)
    for key in ("watches", "replicas", "notifiers", "forbidden_roots"):
        if isinstance(cfg.get(key), (dict, str)):
            cfg[key] = [cfg[key]]          # PowerShell's ConvertTo-Json may unwrap 1-element arrays
        elif not isinstance(cfg.get(key), list):
            cfg[key] = []
    return cfg
