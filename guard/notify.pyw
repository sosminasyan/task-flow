"""TaskFlow Guard user notifier: shows Windows toasts for new/updated alerts (stdlib only).

Runs as the logged-in user (HKCU Run). Reads <state>\\alerts and status\\health.json once a minute.
Options: --once (single pass), --dry-run (print instead of toast).
"""
from __future__ import annotations

import base64
import datetime as _dt
import json
import os
import subprocess
import sys
import time
from xml.sax.saxutils import escape

HOME = os.environ.get("TFGUARD_HOME") or r"C:\ProgramData\TaskFlowGuard"
LOCAL = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "TaskFlowGuard")
SEEN = os.path.join(LOCAL, "seen.json")
HEALTH_STALE_MIN = 15
MAX_TOASTS_PER_PASS = 3
APP_ID = "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe"
CREATE_NO_WINDOW = 0x08000000


def _read_json(path, default=None):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def toast(title: str, text: str, dry_run: bool = False) -> None:
    if dry_run:
        print(f"[toast] {title}: {text}")
        return
    def ps(s: str) -> str:
        return escape(s, {'"': "&quot;"}).replace("'", "''")
    script = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null;"
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null;"
        "$x = New-Object Windows.Data.Xml.Dom.XmlDocument;"
        f"$x.LoadXml('<toast><visual><binding template=\"ToastGeneric\"><text>{ps(title)}</text>"
        f"<text>{ps(text[:400])}</text></binding></visual></toast>');"
        "$t = [Windows.UI.Notifications.ToastNotification]::new($x);"
        f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{APP_ID}').Show($t)"
    )
    enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0",
                       "powershell.exe")
    try:
        subprocess.run([exe, "-NoProfile", "-NonInteractive", "-EncodedCommand", enc], capture_output=True,
                       timeout=60, creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        pass


def check(dry_run: bool = False) -> int:
    seen = _read_json(SEEN, {}) or {}
    shown = 0
    # Extension point: config.json -> "notifiers" (e.g. Telegram later). Not implemented yet;
    # all notifier entries, known or unknown, are ignored. Toasts are always shown.
    adir = os.path.join(HOME, "alerts")
    pending = []
    try:
        names = sorted(os.listdir(adir))
    except OSError:
        names = []
    for name in names:
        if not name.endswith(".json"):
            continue
        a = _read_json(os.path.join(adir, name))
        if not isinstance(a, dict):
            continue
        if a.get("resolved"):
            seen.pop(name, None)
            continue
        sig = f"{a.get('last_utc')}|{a.get('count')}"
        if seen.get(name) != sig:
            pending.append((name, sig, a))
    for name, sig, a in pending[:MAX_TOASTS_PER_PASS]:
        lvl = "Error" if a.get("level") == "error" else "Warning"
        toast(f"Backup guard: {lvl}", str(a.get("text", a.get("code"))), dry_run)
        seen[name] = sig
        shown += 1
    if len(pending) > MAX_TOASTS_PER_PASS:
        toast("Backup guard", f"More alerts: {len(pending) - MAX_TOASTS_PER_PASS}. "
              "Details: python -m tfguard status", dry_run)
        for name, sig, _ in pending[MAX_TOASTS_PER_PASS:]:
            seen[name] = sig
    health = os.path.join(HOME, "status", "health.json")
    try:
        age = (time.time() - os.path.getmtime(health)) / 60
    except OSError:
        age = None
    if age is None or age > HEALTH_STALE_MIN:
        if not seen.get("__health_stale"):
            toast("Backup guard is not running",
                  "No report for more than 15 minutes. Check: python -m tfguard status" if age is not None else
                  "The backup guard state file is missing. Check the installation.", dry_run)
            seen["__health_stale"] = _dt.datetime.now().isoformat(timespec="seconds")
            shown += 1
    else:
        seen.pop("__health_stale", None)
    try:
        _write_json(SEEN, seen)
    except OSError:
        pass
    return shown


def _single_instance():
    import msvcrt
    os.makedirs(LOCAL, exist_ok=True)
    fd = os.open(os.path.join(LOCAL, "notify.lock"), os.O_RDWR | os.O_CREAT)
    try:
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    except OSError:
        os.close(fd)
        return None
    return fd


def main() -> int:
    once = "--once" in sys.argv
    dry = "--dry-run" in sys.argv
    if once:
        check(dry)
        return 0
    lock = _single_instance()
    if lock is None:
        return 0
    while True:
        try:
            check(dry)
        except Exception:  # noqa: BLE001 - the notifier must never die
            pass
        time.sleep(60)


if __name__ == "__main__":
    sys.exit(main())
