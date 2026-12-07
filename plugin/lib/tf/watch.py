"""tf-watch — the watchdog's eyes. One call, every registered project, a short answer; no model involved.

    python watch.py                  the summary (what a scheduled watchdog chat runs every 10 minutes)
    python watch.py --nudged <pid>   the watchdog sent "continue" to that project's chat
    python watch.py --skip <words>   leave projects whose name or folder contains these words alone
    python watch.py --prompt         the text of the watchdog's scheduled task (the panel's Watchman button uses it)

The answer is made for a cheap model: "ALL OK" when nothing needs doing (the run ends in one line), else one line
per action: CONTINUE (send "continue" to the chat of that folder), INTERVAL (change the schedule). Notices to the
owner (a window waits, a question waits, a chat cannot be raised) are sent from here — the chat does nothing for them.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tf import config, db, journal, notify, observer, paths  # noqa: E402
from tf.hub import Hub  # noqa: E402
from tf.store import Store  # noqa: E402

TASK_ID = "tf-watchdog"


def _progress_sig(root: Path) -> str:
    st = Store(root)
    try:
        p = st.progress()
        return f"{p['done']}/{p['total']}/{len(st.queue())}"
    finally:
        st.close()


def check(hub: Hub | None = None, skip: list[str] | None = None, cfg: dict | None = None) -> dict:
    """The state of every project and what to do about it."""
    hub = hub or Hub()
    cfg = cfg or config.load()
    w = cfg.get("watch") or {}
    stall, max_n = int(w.get("stall_min") or 10), int(w.get("max_nudges") or 3)
    now = db.now()
    out: list[dict] = []
    lw = observer.limit_wait(hub)
    if not lw and hub.get("limit_wait"):
        hub.put("limit_wait", None)                       # the limit came back: those who waited may go on
        journal.write("watch", "the 5-hour limit was reset — projects that waited may go on")
    for p in hub.projects(include_finished=False):
        root = Path(p["path"])
        if not (root / paths.PROJECT_DIR).is_dir():
            continue
        if any(s.lower() in (p["name"] + " " + p["path"]).lower() for s in skip or [] if s):
            continue
        item = {"id": p["id"], "name": p["name"], "path": p["path"], "state": "", "do": "", "why": ""}
        try:
            sc = observer.scan(hub, root, p["id"], p["name"], force=True, cfg=cfg)
        except Exception as e:                          # a broken project must not blind the watchdog to the others
            item.update(state="error", why=f"{type(e).__name__}: {e}"[:120])
            out.append(item)
            continue
        item["flags"] = sc.get("flags") or []
        busy = observer.busy(hub, p["id"])
        kv = hub.get(f"watch:{p['id']}") or {"n": 0, "last": 0, "sig": "", "failed": False}
        sig = _progress_sig(root)
        if kv.get("sig") and sig != kv["sig"]:
            kv = {"n": 0, "last": 0, "sig": sig, "failed": False}        # it moved after a nudge: the count starts afresh
        if sc.get("stop"):
            item.update(state="stopped", why="the owner pressed Stop")
        elif lw:
            item.update(state="limit", why=f"waiting for the limit reset until {lw.get('until') or '?'}")
        elif sc.get("confirm_wait"):
            item.update(state="owner", why="waiting for confirmation in the app window")
            notify.owner(hub, p["id"], "confirm", "The chat is waiting for confirmation in the app window — without you it stands still.", title=f"{p['name']}: confirmation needed")
        elif not sc.get("queue"):
            q = [x for x in sc.get("questions") or [] if not x["can_decide"]]
            item.update(state="owner" if (sc.get("waiting_tasks") or q) else "done",
                        why="waiting for your answer" if (sc.get("waiting_tasks") or q) else "queue is empty")
        elif busy:
            item.update(state="working", why=busy)
        elif (sc.get("quiet_min") or 0) < stall:
            item.update(state="working", why=f"silence {sc.get('quiet_min') or 0} min")
        elif kv.get("failed"):
            item.update(state="failed", why="three \"continue\" to no effect — the owner was told")
        elif kv["n"] >= max_n:
            kv["failed"] = True
            item.update(state="failed", why=f"\"continue\" {kv['n']} times without movement")
            notify.owner(hub, p["id"], "watch.fail", f"Cannot wake the project \"{p['name']}\": sent \"continue\" {kv['n']} times, the work did not move. "
                         "Open its chat.", title=f"Watchman: {p['name']} stands still", dedupe_min=0)
            hub.event(p["id"], "watch.fail", {"nudges": kv["n"]})
            journal.write("watch", f"cannot wake: \"continue\" {kv['n']} times without movement", p["name"])
        elif now - float(kv.get("last") or 0) < stall * 60:
            item.update(state="nudged", why="\"continue\" already sent, waiting")
        else:
            item.update(state="stalled", do="nudge", why=f"standing still {sc.get('quiet_min')} min, queue {sc.get('queue')}")
        kv["sig"] = sig
        hub.put(f"watch:{p['id']}", kv)
        out.append(item)
    return {"ts": now, "projects": out, "limit_wait": lw}


def nudged(pid: str, hub: Hub | None = None) -> None:
    hub = hub or Hub()
    kv = hub.get(f"watch:{pid}") or {"n": 0, "last": 0, "sig": "", "failed": False}
    kv["n"] = int(kv.get("n") or 0) + 1
    kv["last"] = db.now()
    hub.put(f"watch:{pid}", kv)
    st = hub.get("watch:last") or {}
    st["interventions"] = int(st.get("interventions") or 0) + 1
    hub.put("watch:last", st)
    hub.event(pid, "watch.nudge", {"n": kv["n"]})
    journal.write("watch", f"the watchman sent \"continue\" (#{kv['n']} in a row)", (hub.project(pid) or {}).get("name", ""))


def render(r: dict, hub: Hub) -> str:
    """The answer for the watchdog chat. Short on purpose: every run is paid for."""
    acts = [p for p in r["projects"] if p["do"] == "nudge"]
    st = hub.get("watch:last") or {}
    quiet = all(p["state"] in ("done", "stopped") for p in r["projects"])
    want = 30 if quiet else 10
    st.update(ts=r["ts"], runs=int(st.get("runs") or 0) + 1, quiet_runs=(int(st.get("quiet_runs") or 0) + 1) if quiet else 0)
    lines: list[str] = []
    cur = int(st.get("interval") or 10)
    if (want == 30 and st["quiet_runs"] >= 3 and cur != 30) or (want == 10 and cur != 10):
        lines.append(f"INTERVAL {want}")
        st["interval"] = want
    for p in acts:
        lines.append(f"CONTINUE {p['path']} {p['id']} | \"{p['name']}\": {p['why']}")
    hub.put("watch:last", st)
    # once an hour a line to the watchdog's log
    if r["ts"] - float(st.get("logged") or 0) >= 3600 or acts:
        try:
            f = paths.home() / "watch-log.md"
            row = time.strftime("%d.%m %H:%M") + " | " + "; ".join(f"{p['name']}: {p['state']}" + (f" ({p['why']})" if p["why"] else "")
                                                                for p in r["projects"]) + (f" | continue: {len(acts)}" if acts else "")
            with open(f, "a", encoding="utf-8") as h:
                h.write(row + "\n")
            st["logged"] = r["ts"]
            hub.put("watch:last", st)
        except OSError:
            pass
    if not lines:
        return "ALL OK | " + ("; ".join(f"{p['name']}: {p['state']}" for p in r["projects"]) or "no active projects")
    return "\n".join(lines)


def status(hub: Hub | None = None) -> dict:
    """For the panel's Watchman button: on or off, the last check, how many times it stepped in."""
    hub = hub or Hub()
    st = hub.get("watch:last") or {}
    last = float(st.get("ts") or 0)
    interval = int(st.get("interval") or 10)
    on = bool(last) and db.now() - last < (interval * 2 + 10) * 60 and not st.get("off")
    return {"on": on, "last": time.strftime("%H:%M", time.localtime(last)) if last else None,
            "minutes_ago": round((db.now() - last) / 60) if last else None, "interventions": int(st.get("interventions") or 0),
            "interval": interval, "prompt": prompt(), "stop_prompt": stop_prompt()}


def _me() -> str:
    return str(Path(__file__).resolve()).replace("\\", "/")


def run_prompt(extra: str = "") -> str:
    """What every scheduled run of the watchdog does. Self-contained: each run starts as a fresh short chat."""
    me = _me()
    return (
        "You are the Task-Flow watchman. Work frugally: no extra reads, files or reasoning.\n"
        f'1. Run one command: python "{me}"\n'
        "2. If the answer starts with \"ALL OK\" — reply with one line \"all ok\" and finish.\n"
        "3. For each \"CONTINUE <folder> <id> | …\" line: call mcp__ccd_session_mgmt__list_sessions, take the most recent non-archived "
        "chat whose cwd matches <folder>; send it mcp__ccd_session_mgmt__send_message with the text \"continue\"; then run "
        f'python "{me}" --nudged <id>. If there is no such chat — send nothing.\n'
        f"4. An \"INTERVAL N\" line: call mcp__scheduled-tasks__update_scheduled_task with taskId={TASK_ID} and cronExpression \"*/N * * * *\".\n"
        "5. The command sends notifications to the owner by itself. Never press confirmation windows, never answer for the owner, never change "
        "project files, never launch agents. Do not remove the schedule yourself — only on the owner's word.\n"
        "Reply — one or two lines: what you did." + (f"\nThe owner's wishes: {extra.strip()}" if extra.strip() else ""))


def prompt() -> str:
    """The text the Watchman button puts into the prompt box (the owner may add their own wishes before sending)."""
    return (
        "Turn on the Task-Flow watchman. Create a scheduled task: mcp__scheduled-tasks__create_scheduled_task with taskId=" + TASK_ID +
        ", title \"Task-Flow watchman\", description \"Watches Task-Flow projects and wakes the ones that stopped\", "
        "cronExpression \"*/10 * * * *\", model — Sonnet (the watchman runs on Sonnet), and prompt — exactly the text between "
        "the lines below (append my wishes at the end, if there are any). Then run it once (mcp__scheduled-tasks__run_scheduled_task) "
        "and reply with one line.\n-----\n" + run_prompt() + "\n-----\nMy wishes: ")


def stop_prompt() -> str:
    return (f"Turn off the Task-Flow watchman: mcp__scheduled-tasks__update_scheduled_task with taskId={TASK_ID} and enabled=false. "
            f'Then run python "{_me()}" --off and reply with one line.')


def main(argv: list[str]) -> int:
    for stream in (sys.stdout,):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    hub = Hub()
    if "--nudged" in argv:
        nudged(argv[argv.index("--nudged") + 1], hub)
        print("recorded")
        return 0
    if "--prompt" in argv:
        print(prompt())
        return 0
    if "--off" in argv:
        st = hub.get("watch:last") or {}
        st["off"] = True
        hub.put("watch:last", st)
        print("the watchman is marked as off")
        return 0
    skip = []
    if "--skip" in argv:
        skip = [x for x in argv[argv.index("--skip") + 1:] if not x.startswith("--")]
    st = hub.get("watch:last") or {}
    if st.get("off"):
        st["off"] = False
        hub.put("watch:last", st)
    print(render(check(hub, skip), hub))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
