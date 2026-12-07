"""The observer, in two layers (2.1).

Layer 1 — a script, no model. Every few minutes (from the hooks while a chat works, from the dispatcher and the
watchdog while it does not) it counts the signs of trouble straight from the stores: minutes of silence with work
left, the orchestrator's own commands since the last executor, steps closed in a batch or without a check,
a step failing again, owner additions delivered but not taken in, questions waiting, the context size.
One line per scan goes to `.project/state/observer/layer1.log`; the flags are kept in the hub for the panel and the
watchdog. It also re-notifies the owner about questions nobody answered and hands overdue questions to the arbiter.

Layer 2 — the observer agent (a mid model) runs only when layer 1 raised a flag, at most once per
`agent_every_min` per project, and gets the ready digest instead of reading everything itself. Its report comes
back through the agent's hand-back call; the SubagentStop hook stores it in ~/.taskflow/observer/.
"""
from __future__ import annotations

import collections
import datetime as _dt
import json
import re
import time
from pathlib import Path

from . import config, db, journal, paths, routing
from .hub import Hub
from .store import Store

MARK = "[Task-Flow Observer]"          # the first line of every report; the hook knows it
WAKE_PREFIXES = ("<agent-message", "[Subagent hand-back]", "[Task-Flow Observer", "<task-notification", "<cross-session-message",
                 "<scheduled-task")
SECRET_RE = re.compile(r"sk-[A-Za-z0-9_\-]{12,}|\b\d{8,10}:[A-Za-z0-9_\-]{30,}|\b[A-Za-z0-9_\-]{40,}\b")
TF = "mcp__plugin_taskflow_tf__"

# flags that call for a cold look by the agent; the rest only go to the panel and the watchdog
AGENT_FLAGS = ("own_work", "batch_close", "unchecked", "repeat_fail", "addendum_stale", "stall")
FLAG_TEXT = {"stall": "standing still with work in the queue", "own_work": "orchestrator does the work itself",
             "batch_close": "steps closed in a batch", "unchecked": "step closed without a check", "repeat_fail": "step failed again",
             "addendum_stale": "addendum not taken into account", "arbiter_due": "question waits for the arbiter",
             "owner_question": "question waits for the owner", "context_big": "big context", "limit": "waiting for the limit reset",
             "confirm": "waiting for confirmation in the window"}


def reports_dir() -> Path:
    return paths.home() / "observer"


def work_dir(root: Path) -> Path:
    return paths.state_dir(root) / "observer"


def settings(cfg: dict | None = None) -> dict:
    return (cfg or config.load()).get("observer") or {}


def enabled(cfg: dict | None = None) -> bool:
    """Layer 2 (the agent) is on unless the owner switched it off; layer 1 always runs."""
    return bool(settings(cfg).get("agent", True))


# ---------- layer 1: counting, no model ----------
def _ensure_ignored(hub: Hub, root: Path) -> None:
    key = f"observer_ignored:{paths.project_id(root, create=False) or root}"
    if hub.get(key):
        return
    f = root / ".gitignore"
    line = ".project/state/observer/"
    try:
        cur = f.read_text(encoding="utf-8") if f.exists() else ""
        if line not in cur.splitlines():
            f.write_text(cur + ("" if cur.endswith("\n") or not cur else "\n") + line + "\n", encoding="utf-8", newline="\n")
    except OSError:
        return
    hub.put(key, True)


def count_own(hub: Hub, pid: str, tool: str) -> None:
    """The orchestrator ran a command or edited a file itself (PostToolUse in the main chat)."""
    k = f"own:{pid}"
    v = hub.get(k) or {}
    v[tool] = int(v.get(tool, 0)) + 1
    hub.put(k, v)


def reset_own(hub: Hub, pid: str) -> None:
    hub.put(f"own:{pid}", {})


def scan(hub: Hub, root: Path, pid: str, name: str = "", force: bool = False, cfg: dict | None = None) -> dict:
    """Layer 1. Cheap: a few queries. Runs at most once per `scan_every_min` unless forced."""
    cfg = cfg or config.load()
    s = settings(cfg)
    now = db.now()
    last = hub.get(f"scan:{pid}")
    if not force and isinstance(last, dict) and now - float(last.get("ts") or 0) < 60 * float(s.get("scan_every_min") or 5):
        return last
    st = Store(root)
    try:
        queue = st.queue()
        work = [t for t in queue if t["status"] != "waiting"]
        cur = st.current_task()
        closed10 = db.row(st.con, "SELECT COUNT(*) c FROM step WHERE status='done' AND updated>?", (now - 600,))["c"]
    finally:
        st.close()
    ev = db.row(hub.con, "SELECT MAX(ts) t FROM event WHERE project_id=? AND kind NOT IN ('observer.flags')", (pid,))["t"] or 0
    seen = db.row(hub.con, "SELECT MAX(seen) t FROM session WHERE project_id=?", (pid,))["t"] or 0
    quiet = round((now - max(ev, seen)) / 60) if max(ev, seen) else None
    own = hub.get(f"own:{pid}") or {}
    own_n = sum(int(v) for v in own.values())
    unchecked = db.row(hub.con, "SELECT COUNT(*) c FROM event WHERE project_id=? AND kind='step.unchecked' AND ts>?", (pid, now - 3600))["c"]
    fails = db.rows(hub.con, "SELECT step_id, COUNT(*) n FROM ticket WHERE project_id=? AND role='executor' AND status IN('fail','late_fail') "
                             "AND ts>? GROUP BY step_id HAVING n>=2", (pid, now - 6 * 3600))
    stale = db.rows(hub.con, "SELECT id, delivered FROM inbox WHERE project_id=? AND status='delivered' AND delivered<?", (pid, now - 900))
    qs = hub.questions(pid)
    after = int(cfg["questions"]["arbiter_after_min"])
    arb = [q for q in qs if q["model_can_decide"] and q["age_min"] >= after]
    owner_q = [q for q in qs if not q["model_can_decide"]]
    ctx = db.row(hub.con, "SELECT tokens FROM context_sample WHERE project_id=? ORDER BY ts DESC LIMIT 1", (pid,))
    tokens = int(ctx["tokens"]) if ctx else 0
    lw = limit_wait(hub, pid)
    conf = hub.get(f"confirm_wait:{pid}")
    stop = bool(hub.flag(pid, "stop"))
    flags: list[str] = []
    bg = busy(hub, pid)
    if work and quiet is not None and quiet >= int(cfg["watch"]["stall_min"]) and not lw and not stop and not conf and not bg:
        flags.append("stall")
    if own_n >= 15:
        flags.append("own_work")
    if closed10 >= 5:
        flags.append("batch_close")
    if unchecked:
        flags.append("unchecked")
    if fails:
        flags.append("repeat_fail")
    if stale:
        flags.append("addendum_stale")
    if arb:
        flags.append("arbiter_due")
    if owner_q:
        flags.append("owner_question")
    if tokens >= 450_000:
        flags.append("context_big")
    if lw:
        flags.append("limit")
    if conf:
        flags.append("confirm")
    out = {"ts": now, "queue": len(work), "waiting_tasks": len(queue) - len(work), "task": (cur or {}).get("title", ""),
           "quiet_min": quiet, "own": own_n, "closed_10min": closed10, "unchecked_1h": unchecked, "repeat_fail": len(fails),
           "addenda_stale": [i["id"] for i in stale], "questions": [{"id": q["id"], "age_min": q["age_min"], "can_decide": bool(q["model_can_decide"])}
                                                                  for q in qs],
           "context_k": tokens // 1000, "busy": bg, "limit_wait": lw, "confirm_wait": conf, "stop": stop, "flags": flags}
    hub.put(f"scan:{pid}", out)
    if flags != ((last or {}).get("flags") if isinstance(last, dict) else None):
        hub.event(pid, "observer.flags", {"flags": flags})
    try:
        _ensure_ignored(hub, root)
        d = work_dir(root)
        d.mkdir(parents=True, exist_ok=True)
        f = d / "layer1.log"
        line = (f"{time.strftime('%d.%m %H:%M')} | queue {len(work)} | silence {quiet if quiet is not None else '—'} min | own commands {own_n} | "
                f"closed in 10 min {closed10} | without check in an hour {unchecked} | repeated failure {len(fails)} | "
                f"addenda not taken into account {len(stale)} | questions {len(qs)}" + (f" (oldest {max(q['age_min'] for q in qs)} min)" if qs else "")
                + f" | context {tokens // 1000}k | flags: {', '.join(flags) or 'none'}")
        old = f.read_text(encoding="utf-8").splitlines()[-499:] if f.exists() else []
        f.write_text("\n".join(old + [line]) + "\n", encoding="utf-8", newline="\n")
    except OSError:
        pass
    _renotify(hub, pid, name, qs, cfg)
    return out


BUSY_MIN = 120          # an agent or a command in the background is trusted this long


def busy(hub: Hub, pid: str) -> str:
    """Work that runs behind a silent chat: agents with tickets, background tasks the hooks saw at the end of a turn."""
    now = db.now()
    s = db.row(hub.con, "SELECT id FROM session WHERE project_id=? ORDER BY seen DESC LIMIT 1", (pid,))
    act = hub.get(f"activity:{s['id']}") if s else None
    if isinstance(act, dict) and now - float(act.get("ts") or 0) < BUSY_MIN * 60:
        if act.get("kind") == "background" or (act.get("kind") == "working" and now - float(act.get("ts") or 0) < 10 * 60):
            return str(act.get("text") or act["kind"])[:80]
    for t in db.rows(hub.con, "SELECT id, agent_id, role FROM ticket WHERE project_id=? AND status='open' AND agent_id!='' AND role!='observer' "
                              "AND ts>?", (pid, now - BUSY_MIN * 60)):
        if not hub.get(f"agent_done:{t['agent_id']}"):
            return f"agent {t['role']}"
    return ""


def limit_wait(hub: Hub, pid: str | None = None) -> dict | None:
    """The 5-hour limit ran out: when it resets (the dispatch refused a ticket and wrote this down)."""
    w = hub.get("limit_wait")
    if not isinstance(w, dict):
        return None
    if float(w.get("until_ts") or 0) and db.now() > float(w["until_ts"]):
        return None
    return w


def _renotify(hub: Hub, pid: str, name: str, qs: list[dict], cfg: dict) -> None:
    """A question the model cannot decide waits: tell the owner again every `renotify_min`, a few times."""
    from . import notify
    every, times = int(cfg["questions"].get("renotify_min") or 15), int(cfg["questions"].get("renotify_times") or 3)
    for q in qs:
        if q["model_can_decide"] or q["age_min"] < every:
            continue
        k = f"q_notified:{q['id']}"
        v = hub.get(k) or {"n": 0, "ts": q["ts"]}
        if v["n"] >= times or db.now() - float(v["ts"]) < 60 * every:
            continue
        hub.put(k, {"n": v["n"] + 1, "ts": db.now()})
        notify.owner(hub, pid, "question.again", f"Still waiting for your answer ({q['age_min']} min): {q['text'][:200]}", title=f"Question — {name}")


def agent_due(hub: Hub, pid: str, scan_out: dict, cfg: dict | None = None) -> list[str]:
    """Layer 2 gate: flags worth a cold look, and not more often than once per `agent_every_min`."""
    s = settings(cfg)
    if not enabled(cfg):
        return []
    hot = [f for f in scan_out.get("flags") or [] if f in AGENT_FLAGS]
    if not hot:
        return []
    last = float(hub.get(f"observer_last:{pid}") or 0)
    if db.now() - last < 60 * float(s.get("agent_every_min") or 30):
        return []
    return hot


def request(hub: Hub, root: Path, pid: str, name: str, sid: str, cfg: dict | None = None) -> str:
    """If layer 1 raised a flag worth a look: issue a ticket, write the digest file and return the order for the orchestrator."""
    if hub.get(f"observer_off:{sid}"):
        return ""
    sc = scan(hub, root, pid, name, cfg=cfg)
    hot = agent_due(hub, pid, sc, cfg)
    if not hot:
        return ""
    prev = hub.get(f"observer_asked:{sid}")
    if prev:
        t = routing.Router(hub).ticket(prev)
        if t and t["status"] == "open" and not t["agent_id"]:
            hub.put(f"observer_off:{sid}", True)
            journal.write("observer", "the observer agent does not launch in this chat — not asking again", name, sid)
            return ""
    since = float(hub.get(f"observer_last:{pid}") or 0) or db.now() - 1800
    d = routing.Router(hub).dispatch(pid, "observer")
    ticket = d["ticket"]
    hub.put(f"observer_last:{pid}", db.now())
    hub.put(f"observer_asked:{sid}", ticket)
    hub.put(f"observer_ticket:{ticket}", {"pid": pid, "sid": sid, "since": since, "until": db.now(), "name": name, "flags": hot})
    wd = work_dir(root)
    wd.mkdir(parents=True, exist_ok=True)
    for old in wd.glob("*.txt"):               # digests of looks that never reported
        try:
            if time.time() - old.stat().st_mtime > 6 * 3600:
                old.unlink()
        except OSError:
            pass
    f = wd / f"{ticket}.txt"
    head = "REASON (the observer script raised flags): " + "; ".join(FLAG_TEXT.get(x, x) for x in hot) + "\nScript counts: " + json.dumps(
        {k: v for k, v in sc.items() if k not in ("ts",)}, ensure_ascii=False) + "\n\n"
    f.write_text(head + digest(hub, root, pid, name, sid, since), encoding="utf-8", newline="\n")
    rel = f.relative_to(root).as_posix()
    effort = f', effort="{d["effort"]}"' if d.get("effort") else ""
    journal.write("observer", f"flags {', '.join(hot)}: ticket {ticket}, digest {rel}", name, sid)
    return ("Task-Flow · observer: the script noticed something wrong (" + ", ".join(FLAG_TEXT.get(x, x) for x in hot) + "). In one call, without "
            f'waiting for anything, launch the agent: Agent(subagent_type="taskflow:tf-observer", model="{d["model"]}"{effort}, '
            f'description="Plugin observer", run_in_background=true, prompt="TF-TICKET: {ticket}\\nDigest for the report: {rel}"). '
            "Its report is saved by itself: no tf_result needed, do not retell the report. Go on with your work right away.")


# ---------- the digest ----------
def _scrub(text: str) -> str:
    return SECRET_RE.sub("[hidden]", text)


def _short(text: str, n: int, tail: bool = False) -> str:
    t = " ".join(str(text).split())
    if len(t) <= n:
        return t
    return ("…" + t[-n:]) if tail else (t[:n] + "…")


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text")


def _ts(iso: str) -> float:
    try:
        return _dt.datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def turns(transcript: str | Path, since: float, tail_bytes: int = 4_000_000) -> list[dict]:
    """The main thread of a chat since `since`, one entry per turn: who started it, what ran, how it ended."""
    p = Path(transcript)
    out: list[dict] = []
    cur: dict | None = None
    try:
        size = p.stat().st_size
        with open(p, "rb") as h:
            h.seek(max(0, size - tail_bytes))
            raw = h.read().decode("utf-8", errors="replace")
    except OSError:
        return out
    lines = raw.splitlines()
    if size > tail_bytes:
        lines = lines[1:]                       # the first line is cut in the middle
    for line in lines:
        try:
            o = json.loads(line)
        except ValueError:
            continue
        if not isinstance(o, dict) or o.get("isSidechain"):
            continue
        t = o.get("type")
        if t == "user":
            c = (o.get("message") or {}).get("content")
            if isinstance(c, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in c):
                if cur:
                    for b in c:
                        if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("is_error"):
                            cur["errors"].append(_short(_text_of(b.get("content")), 160))
                continue
            text = _text_of(c)
            if not text.strip():
                continue
            cur = None
            if _ts(o.get("timestamp") or "") < since:
                continue
            head = text.lstrip()[:300]
            cur = {"ts": _ts(o.get("timestamp") or ""), "owner": not (head.startswith(WAKE_PREFIXES) or "[Subagent hand-back]" in head),
                   "text": text, "tools": collections.Counter(), "agents": [], "errors": [], "end": ""}
            out.append(cur)
        elif t == "assistant" and cur is not None:
            for b in (o.get("message") or {}).get("content") or []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_use":
                    name = str(b.get("name") or "")
                    cur["tools"][name.replace(TF, "")] += 1
                    if name in ("Agent", "Task"):
                        i = b.get("input") or {}
                        cur["agents"].append(f"{str(i.get('subagent_type') or '?').replace('taskflow:', '')}/{i.get('model') or '-'}")
                elif b.get("type") == "text" and str(b.get("text") or "").strip():
                    cur["end"] = b["text"]
    return out


def digest(hub: Hub, root: Path, pid: str, name: str, sid: str, since: float, max_chars: int = 14000) -> str:
    now = db.now()
    hm = lambda ts: time.strftime("%H:%M", time.localtime(ts))  # noqa: E731
    L = [f"OBSERVER DIGEST · project \"{name}\" · chat {sid[:8]} · window {hm(since)}–{hm(now)} ({round((now - since) / 60)} min)"]
    st = Store(root)
    try:
        cur = st.current_task()
        if cur:
            pr = st.progress(cur["id"])
            L.append(f"Task #{cur['id']} \"{_short(cur['title'], 90)}\" — {pr['percent']}% (steps done {pr['done']} of {pr['total']}). "
                     f"Tasks in the queue: {len(st.queue())}.")
        else:
            L.append("No current task (the queue is empty).")
    finally:
        st.close()
    last = db.row(hub.con, "SELECT tokens FROM context_sample WHERE session_id=? ORDER BY ts DESC LIMIT 1", (sid,))
    if last:
        L.append(f"Chat context: {last['tokens'] // 1000}k tokens (the mark of {int(config.load()['context']['limit']) // 1000}k is only a reminder).")
    s = hub.session(sid) or {}
    tr = s.get("transcript") or ""
    if tr:
        L.append(f"Full conversation (only if the digest is not enough; read it in pieces with Grep, not whole): {tr}")
    L += ["", "== Orchestrator turns =="]
    ts_list = turns(tr, since) if tr else []
    if not ts_list:
        L.append("(no new turns found in the conversation in this window)")
    for i, t in enumerate(ts_list[-14:], 1):
        who = "OWNER wrote" if t["owner"] else "WAKE-UP (report from an agent or background task)"
        L.append(f"#{i} {hm(t['ts'])} {who}: \"{_scrub(_short(t['text'], 420 if t['owner'] else 140))}\"")
        own = ", ".join(f"{k}×{v}" for k, v in t["tools"].most_common(9)) or "ran nothing"
        L.append(f"   ran itself: {own}" + (f" · agents: {', '.join(t['agents'][:8])}" if t["agents"] else " · launched no agents"))
        if t["errors"]:
            L.append(f"   tool errors: {len(t['errors'])} — " + " | ".join(_scrub(e) for e in t["errors"][:3]))
        L.append(f"   end of turn: \"{_scrub(_short(t['end'], 320, tail=True))}\"" if t["end"] else "   end of turn: no text")
    L += ["", "== Plugin journal (time | project | chat | event | what happened) =="]
    jl = journal.tail(90, project=name, since=since)
    L += [_scrub(_short(x, 260)) for x in jl] or ["(empty)"]
    L += ["", "== Agents by ticket =="]
    tk = db.rows(hub.con, "SELECT * FROM ticket WHERE project_id=? AND ts>? AND role!='observer' ORDER BY ts", (pid, since))
    for t in tk[-25:]:
        mins = round(((t["closed"] or now) - t["ts"]) / 60, 1)
        L.append(f"{hm(t['ts'])} {t['role']} · {t['slot']} · {t['status']} · {mins} min" + (f" · {_scrub(_short(t['note'] or '', 110))}" if t["note"] else ""))
    if not tk:
        L.append("(no agents were launched by ticket in this window)")
    text = "\n".join(L)
    return text if len(text) <= max_chars else text[:max_chars] + "\n… (digest cut)"


# ---------- the report ----------
def last_text(transcript: str | Path) -> str:
    """What an agent reported, from its own transcript. In the app an agent hands its report back with a tool call
    (SubagentHandback, input.message) — there is often no closing text block at all (that is why 2.0 saved empty files)."""
    try:
        lines = Path(transcript).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    for line in reversed(lines):
        try:
            o = json.loads(line)
        except ValueError:
            continue
        if not isinstance(o, dict) or o.get("type") != "assistant":
            continue
        content = (o.get("message") or {}).get("content")
        for b in reversed(content if isinstance(content, list) else []):
            if isinstance(b, dict) and b.get("type") == "tool_use" and "handback" in str(b.get("name") or "").lower():
                msg = (b.get("input") or {}).get("message") or (b.get("input") or {}).get("result") or ""
                if str(msg).strip():
                    return str(msg)
        text = _text_of(content)
        if text.strip():
            return text
    return ""


def save_report(hub: Hub, ticket: dict, text: str) -> Path | None:
    """Store the observer's answer where the plugin's maintainer will pick it up; close the ticket."""
    info = hub.get(f"observer_ticket:{ticket['id']}") or {}
    if info.get("saved"):
        return None
    name = info.get("name") or (hub.project(ticket["project_id"]) or {}).get("name", "")
    d = reports_dir()
    d.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^\w\-]+", "-", name, flags=re.U).strip("-")[:40] or "project"
    f = d / f"{time.strftime('%Y-%m-%d_%H-%M')}_{slug}_{ticket['id'][:4]}.md"
    window = ""
    if info.get("since"):
        window = f"{time.strftime('%d.%m %H:%M', time.localtime(info['since']))}–{time.strftime('%H:%M', time.localtime(info.get('until') or db.now()))}"
    head = [f"# Observer · {name} · {time.strftime('%d.%m.%Y %H:%M')}",
            f"Chat: {str(info.get('sid') or '')[:8]} | Window: {window or '—'} | Model: {ticket['slot']} | Ticket: {ticket['id']}", ""]
    body = _scrub(text.strip()) or "(the observer gave no answer)"
    f.write_text("\n".join(head) + body + "\n", encoding="utf-8", newline="\n")
    hub.put(f"observer_ticket:{ticket['id']}", {**info, "saved": str(f)})
    try:
        routing.Router(hub).close(ticket["id"], "pass", "observer report saved")
    except Exception:
        pass
    p = hub.project(ticket["project_id"])
    if p:
        try:
            (work_dir(Path(p["path"])) / f"{ticket['id']}.txt").unlink()
        except OSError:
            pass
    hub.event(ticket["project_id"], "observer.report", {"file": f.name})
    journal.write("observer", f"report saved: {f.name}", name, str(info.get("sid") or ""))
    return f


def reports(include_done: bool = False, last: int = 40) -> list[dict]:
    d = reports_dir()
    out = []
    for f in sorted(d.glob("*.md"))[-last:] + (sorted((d / "done").glob("*.md"))[-last:] if include_done else []):
        try:
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        body = [x for x in lines[2:] if x.strip() and not x.startswith(MARK)]
        out.append({"file": str(f), "title": lines[0].lstrip("# ") if lines else f.name, "first_line": _short(body[0], 200) if body else "",
                    "done": f.parent.name == "done"})
    return out


def mark_done() -> int:
    """Move the reports already used for a fix to `done/`, so the next fix starts from fresh ones."""
    d = reports_dir()
    (d / "done").mkdir(parents=True, exist_ok=True)
    n = 0
    for f in d.glob("*.md"):
        try:
            f.replace(d / "done" / f.name)
            n += 1
        except OSError:
            pass
    return n
