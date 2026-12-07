"""Telling the owner: a Windows toast from plain Python (PowerShell + WinRT, nothing to install).

2.1: every notice goes out from the process that knows about it — the MCP server on `tf_inbox ask`, a hook on a
confirmation window, the watchdog — without needing the mod or the dispatcher. The mod still shows its own
notice in the app when it runs; the event `notify` in the hub lets the panel list what was sent.
"""
from __future__ import annotations

import os
import subprocess
import sys
import zlib

_PS = r"""
$ErrorActionPreference='Stop'
[Console]::InputEncoding=[System.Text.Encoding]::UTF8
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType=WindowsRuntime] | Out-Null
$t=[Console]::In.ReadLine(); $b=[Console]::In.ReadLine()
$x=New-Object Windows.Data.Xml.Dom.XmlDocument
$x.LoadXml('<toast><visual><binding template="ToastGeneric"><text></text><text></text></binding></visual></toast>')
$n=$x.GetElementsByTagName('text'); $n.Item(0).InnerText=$t; $n.Item(1).InnerText=$b
$app='{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($x))
"""

# kinds of notices (the event `notify` carries one of these)
KINDS = {"question": "question to the owner", "question.again": "question repeated", "confirm": "waiting for confirmation in the window",
         "limit": "limit ran out", "queue.done": "queue finished", "watch.fail": "the watchman cannot wake the chat",
         "stalled": "orchestrator stalled", "context": "big context"}


def _one(s: str) -> str:
    return " ".join(str(s).split())[:300]


def _disabled() -> bool:
    return bool(os.environ.get("TASKFLOW_NO_TOAST"))


def toast(title: str, body: str) -> bool:
    """Show a toast and wait for PowerShell (up to 20 s). True when Windows accepted it."""
    if sys.platform != "win32" or _disabled():
        return False
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        p = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS],
                           input=f"{_one(title)}\n{_one(body)}\n",
                           text=True, encoding="utf-8", capture_output=True, timeout=20, creationflags=flags)
        return p.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def toast_async(title: str, body: str) -> bool:
    """Show a toast without waiting: a hook or a tool call must not stall for PowerShell's start-up."""
    if sys.platform != "win32" or _disabled():
        return False
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        p = subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS], stdin=subprocess.PIPE,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags, close_fds=True)
        p.stdin.write(f"{_one(title)}\n{_one(body)}\n".encode("utf-8"))
        p.stdin.close()                       # the text is in the pipe: PowerShell goes on after we are gone
        return True
    except OSError:
        return False


def owner(hub, pid: str | None, kind: str, text: str, title: str = "", wait: bool = False, dedupe_min: float = 10) -> bool:
    """Tell the owner: a toast now, and an event the panel shows. The same notice is not repeated within `dedupe_min`."""
    from . import db
    key = f"notified:{kind}:{pid}:{zlib.crc32(_one(text).encode('utf-8'))}"
    try:
        last = float(hub.get(key) or 0)
        if dedupe_min and db.now() - last < 60 * dedupe_min:
            return False
        hub.put(key, db.now())
        name = ((hub.project(pid) or {}).get("name") if pid else "") or "Task-Flow"
        hub.event(pid, "notify", {"kind": kind, "text": _one(text)[:200]})
    except Exception:
        name = "Task-Flow"
    head = title or f"{name}: {KINDS.get(kind, 'Task-Flow')}"
    return toast(head, text) if wait else toast_async(head, text)
