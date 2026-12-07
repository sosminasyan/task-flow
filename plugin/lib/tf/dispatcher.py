"""Local HTTP API of Task-Flow (127.0.0.1 only). The mod, and later a Telegram bot, drive the
system through it. It is a thin face over the same library the hooks and tools use: if it
is down, work in Claude Code goes on; hooks start it again at the next chat.
Run: python dispatcher.py"""
from __future__ import annotations

import hmac
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tf import __version__, config, db, gitx, guardian, hub as hubmod, migrate, paths, routing  # noqa: E402
from tf.hub import Hub  # noqa: E402
from tf.store import Store  # noqa: E402
from tf.usage import Context, Usage  # noqa: E402


class ApiError(Exception):
    def __init__(self, msg: str, code: int = 400):
        super().__init__(msg)
        self.code = code


def _pid(hub: Hub, q: dict, must: bool = True) -> str | None:
    """A project is named by id or by any path inside it."""
    v = q.get("project") or q.get("path") or ""
    if v and hub.project(v):
        return v
    if v:
        root = paths.find_project_root(v)
        if root:
            return hub.register_project(root)["id"]
    if must:
        raise ApiError("Project not found: pass project=<id> or path=<project folder>", 404)
    return None


def _store(hub: Hub, pid: str) -> Store:
    p = hub.project(pid)
    root = Path(p["path"])
    if migrate.needs_migration(root):
        migrate.migrate(root)
    return Store(root)


def _local_time(iso_utc: str | None) -> str | None:
    """`2026-12-05T10:00:00Z` -> `05.12 13:00` in the PC's own time."""
    if not iso_utc:
        return None
    try:
        import datetime as _dt
        d = _dt.datetime.fromisoformat(iso_utc.replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=_dt.timezone.utc)
        return d.astimezone().strftime("%d.%m %H:%M")
    except ValueError:
        return iso_utc


# ---------- handlers: (hub, query-or-body) -> dict ----------
def state(hub: Hub, q: dict) -> dict:
    """Everything the mod needs for its bar and panel in one call."""
    hub.put("mod_seen", db.now()) if q.get("client") == "mod" else None
    pid = _pid(hub, q, must=False)
    cfg = config.load()
    out: dict = {"version": __version__, "limits": Usage(hub, cfg).limits(), "profile": cfg["profile"], "project": None}
    if not pid:
        return out
    p = hub.project(pid)
    st = _store(hub, pid)
    try:
        cur = st.current_task()
        out["project"] = {"id": pid, "name": p["name"], "status": p["status"], "priority": p["priority"], "path": p["path"]}
        out["queue"] = st.queue()
        out["progress"] = st.progress()["percent"]
        if cur:
            nxt = st.next_steps(cur["id"])["steps"]
            out["task"] = {"id": cur["id"], "title": cur["title"], "status": cur["status"], "stopped_at": cur["stopped_at"],
                           "progress": st.progress(cur["id"]), "next": f"{nxt[0]['label']} {nxt[0]['title']}" if nxt else ""}
    finally:
        st.close()
    out["working"] = hub.is_working(pid, 3 * 3600)
    out["activity"] = activity(hub, pid, q.get("session") or "")
    if out["activity"] and q.get("session"):
        out["working"] = out["activity"]["kind"] in BUSY and out["activity"]["minutes"] < 180
    # 2.1: "busy" is the store's word, not the chat's: a turn, live agents with tickets, or background work the hooks saw
    from tf import observer, watch
    bg = observer.busy(hub, pid)
    out["busy"] = bool(bg) or bool(out["activity"] and out["activity"]["kind"] == "working" and out["activity"]["minutes"] < 2)
    out["busy_why"] = bg
    if out["busy"]:
        out["working"] = True
    sc = hub.get(f"scan:{pid}")
    out["flags"] = [{"code": f, "text": observer.FLAG_TEXT.get(f, f)} for f in (sc.get("flags") if isinstance(sc, dict) else []) or []]
    out["limit_wait"] = observer.limit_wait(hub)
    ws = watch.status(hub)
    out["watch"] = {k: v for k, v in ws.items() if k not in ("prompt", "stop_prompt")}
    out["stop"] = bool(hub.flag(pid, "stop"))
    out["questions"] = [{"id": x["id"], "text": x["text"], "options": x["options"], "age_min": x["age_min"],
                         "model_can_decide": bool(x["model_can_decide"])} for x in hub.questions(pid)]
    out["questions_count"] = len(out["questions"])
    out["inbox_pending"] = len(hub.pending_inbox(pid))
    sid = q.get("session") or ""
    last = db.row(hub.con, "SELECT tokens, session_id FROM context_sample WHERE project_id=? " + ("AND session_id=? " if sid else "")
                  + "ORDER BY ts DESC LIMIT 1", (pid, sid) if sid else (pid,))
    if last:
        out["context"] = Context(hub, cfg).state(pid, last["session_id"], last["tokens"])
    g = guardian.status(pid, cfg)
    gp = g.get("project") or {}
    snap = gp.get("last_snapshot") or {}
    out["backups"] = {"installed": g["installed"], "alive": g.get("alive", False), "registered": bool(gp),
                      "last": _local_time(snap.get("created_utc")), "files": snap.get("files"),
                      "complete": snap.get("complete"), "error": gp.get("last_error")}
    after = int(q.get("after") or 0)
    out["events"] = hub.events(after, pid, limit=100) if after else []
    out["last_event"] = (db.row(hub.con, "SELECT COALESCE(MAX(id),0) m FROM event")["m"])
    return out


BUSY = ("working", "background", "blocked")


def activity(hub: Hub, pid: str, sid: str = "") -> dict | None:
    """What the chat is doing, as the hooks last saw it: works itself, agents work in the background,
    waits for the owner, stopped with work left… The mod shows it so "silent" never looks like "dead"."""
    act = hub.get(f"activity:{sid}") if sid else None
    if not isinstance(act, dict):
        s = db.row(hub.con, "SELECT id FROM session WHERE project_id=? ORDER BY seen DESC LIMIT 1", (pid,))
        act = hub.get(f"activity:{s['id']}") if s else None
    if not isinstance(act, dict):
        return None
    return {"kind": str(act.get("kind") or ""), "text": str(act.get("text") or ""),
            "minutes": round(max(0.0, db.now() - float(act.get("ts") or db.now())) / 60, 1)}


def sample(hub: Hub, b: dict) -> dict:
    """The mod (or a status line script) reports what the app knows: real limits and context fill."""
    hub.put("mod_seen", db.now())
    if b.get("limits"):
        Usage(hub).record_limits(b["limits"])
    pid = _pid(hub, b, must=False)
    out: dict = {"ok": True}
    if pid and b.get("session") and b.get("context_tokens"):
        hub.touch_session(b["session"], pid)
        out["context"] = Context(hub).sample(pid, b["session"], int(b["context_tokens"]), b.get("window"))
    return out


RESULT_TEXT = {"open": "working", "pass": "accepted", "fail": "rejected", "late_fail": "defect found later", "cancelled": "cancelled"}


def agents(hub: Hub, q: dict) -> dict:
    """Tickets as the Agents tab shows them: "Now" — who works now, "History" — every finished run.
    Filters: task, model, day (YYYY-MM-DD), all=1 — every project."""
    pid = _pid(hub, q, must=not q.get("all"))
    where, args = ["role!='observer' OR status!='pass'"], []
    if pid and not q.get("all"):
        where.append("project_id=?")
        args.append(pid)
    if q.get("task"):
        where.append("task_id=?")
        args.append(int(q["task"]))
    if q.get("model"):
        where.append("slot LIKE ?")
        args.append(q["model"] + "%")
    if q.get("day"):
        import datetime as _dt
        d0 = _dt.datetime.fromisoformat(q["day"]).timestamp()
        where.append("ts>=? AND ts<?")
        args += [d0, d0 + 86400]
    rows = db.rows(hub.con, "SELECT * FROM ticket WHERE " + " AND ".join(f"({w})" for w in where) + " ORDER BY ts DESC LIMIT ?",
                   (*args, int(q.get("limit") or 80)))
    names = {p["id"]: p["name"] for p in hub.projects()}
    stores: dict = {}
    out = []
    try:
        for t in rows:
            step = ""
            if t["step_id"]:
                try:
                    if t["project_id"] not in stores:
                        stores[t["project_id"]] = _store(hub, t["project_id"])
                    s_ = stores[t["project_id"]].step(t["step_id"])
                    step = f"{s_['label']} {s_['title']}"
                except Exception:
                    step = f"step {t['step_id']}"
            live = t["status"] == "open" and bool(t["agent_id"]) and not hub.get(f"agent_done:{t['agent_id']}")
            end = t["closed"] or (db.now() if live else t["ts"] + (t["duration"] or 0))
            out.append({"ticket": t["id"], "role": t["role"], "model": t["slot"], "effort": t["effort"], "status": t["status"],
                        "result": ("working" if live else "awaiting acceptance" if t["agent_id"] else "not launched") if t["status"] == "open"
                        else RESULT_TEXT.get(t["status"], t["status"]), "live": live, "step": step, "task_id": t["task_id"],
                        "project": names.get(t["project_id"], ""), "class": t["cls"], "agent_id": t["agent_id"], "note": t["note"],
                        "tokens": t["tokens"], "calls": hub.get(f"calls:{t['id']}"), "cost": round(t["cost"]),
                        "minutes": round(max(0.0, (t["duration"] or (end - t["ts"]))) / 60, 1),
                        "at": time.strftime("%d.%m %H:%M", time.localtime(t["ts"])), "day": time.strftime("%Y-%m-%d", time.localtime(t["ts"]))})
    finally:
        for st in stores.values():
            st.close()
    now = [a for a in out if a["live"]]
    history = [a for a in out if not a["live"]]        # incl. a ticket whose agent is done but tf_result not yet called
    return {"agents": out, "active": now, "now": now, "history": history}


def usage(hub: Hub, q: dict) -> dict:
    pid = _pid(hub, q, must=False)
    u = Usage(hub).breakdown(pid)
    # 2.1: shares by model and role from the chats' own transcripts (each reply counted once); the real % of the week and
    # of 5 hours come only from the app. A % per model is not shown: there is no reliable way to split the week's figure.
    if pid:
        from tf import ledger
        try:
            u["ledger"] = ledger.summary(hub.project(pid)["path"], None, days=int(q.get("days") or 7))
        except Exception as e:
            u["ledger"] = {"error": f"{type(e).__name__}: {e}"}
    if pid:
        st = _store(hub, pid)
        try:
            for row in u["by_task"]:
                try:
                    row["title"] = st._task(row["key"])["title"] if row["key"] else "outside tasks"
                except Exception:
                    row["title"] = f"task {row['key']}"
        finally:
            st.close()
    else:
        names = {p["id"]: p["name"] for p in hub.projects()}
        for row in u["by_project"]:
            row["title"] = names.get(row["key"], row["key"] or "outside projects")
    r = routing.Router(hub).summary(pid)
    f = Usage(hub).percent_per_unit()
    for key in ("wasted_cost", "total_cost", "saved_vs_strong"):          # the owner reads % of the weekly limit, not units
        r[key.replace("_cost", "") + "_percent"] = round(r[key] * f, 2) if f else None
    for c in r["cells"]:
        c["percent"] = round(c["cost"] * f, 2) if f else None
    for c in r["roles"]:
        c["percent"] = round(c["cost"] * f, 2) if f else None
    u["routing"] = r
    rows = db.rows(hub.con, "SELECT * FROM event WHERE kind IN ('agent.planned','agent.result','agent.blamed','routing.changed') "
                            "AND (project_id=? OR project_id IS NULL OR ?='') ORDER BY id DESC LIMIT 25", (pid or "", pid or ""))
    for e in rows:
        e["data"] = json.loads(e["data"] or "{}")
    u["switches"] = rows[::-1]            # who got what, when and why — oldest first
    return u


def get_config(hub: Hub, q: dict) -> dict:
    cfg = config.load()
    p = config.profile(cfg)
    return {"profile": cfg["profile"], "profiles": {k: v.get("title", k) for k, v in cfg["profiles"].items()},
            "models": list(config.MODELS), "efforts": list(config.EFFORTS), "role_titles": config.ROLES,
            "orchestrator": p["orchestrator"], "roles": p["roles"], "ladder": p["ladder"],
            "start_policy": routing.Router(hub, cfg).policy(), "weights": cfg["weights"]}


def set_config(hub: Hub, b: dict) -> dict:
    try:
        if "profile" in b:
            config.update({"profile": b["profile"]})
        if "role" in b:
            config.set_role(b["role"], b["model"], b.get("effort") or None)
        if "ladder" in b:
            config.set_ladder(b["ladder"])
    except (config.ConfigError, KeyError) as e:
        raise ApiError(str(e)) from e
    hub.event(None, "routing.changed", {"by": "owner", "change": {k: b[k] for k in b if k != "project"}})
    return get_config(hub, {})


def inbox_add(hub: Hub, b: dict) -> dict:
    pid = _pid(hub, b)
    text = (b.get("text") or "").strip()
    if not text:
        raise ApiError("Empty addendum")
    kind = "force" if b.get("force") else "addendum"
    return {"id": hub.add_inbox(pid, text, kind, b.get("short") or ""), "working": hub.is_working(pid)}


def stop(hub: Hub, b: dict) -> dict:
    pid = _pid(hub, b)
    if b.get("clear"):
        hub.clear_flag(pid, "stop")
    else:
        hub.set_flag(pid, "stop", "1")
        hub.event(pid, "stop", {"force": bool(b.get("force"))})
    return {"stop": bool(hub.flag(pid, "stop"))}


def answer(hub: Hub, b: dict) -> dict:
    try:
        q = hub.answer(int(b["id"]), b.get("text") or "")
    except (ValueError, KeyError) as e:
        raise ApiError(str(e)) from e
    return {"ok": True, "question": q["text"]}


def projects(hub: Hub, q: dict) -> dict:
    out = []
    for p in hub.projects():
        item = {"id": p["id"], "name": p["name"], "path": p["path"], "status": p["status"], "priority": p["priority"],
                "working": hub.is_working(p["id"]), "exists": Path(p["path"]).is_dir()}
        out.append(item)
    return {"projects": out}


def project_set(hub: Hub, b: dict) -> dict:
    try:
        return {"project": hub.set_project(_pid(hub, b), status=b.get("status"), priority=b.get("priority"), name=b.get("name"))}
    except ValueError as e:
        raise ApiError(str(e)) from e


def project_new(hub: Hub, b: dict) -> dict:
    name, path = (b.get("name") or "").strip(), (b.get("path") or "").strip()
    if not name or not path:
        raise ApiError("A project name and folder are needed")
    root = Path(path)
    info = migrate.init_project(root, name, b.get("about") or "")
    p = hub.register_project(root, name)
    gitx.savepoint(root, "project memory: created (task-flow 2.0)")
    g = guardian.register(p["id"], p["name"], p["path"])
    return {"project": p, "created": info["created"], "backup": g.get("ok", False)}


def report(hub: Hub, q: dict) -> dict:
    from tf import reports, tools
    pid = _pid(hub, q)
    ctx = tools.Ctx(hub.project(pid)["path"])
    return reports.task_report(ctx, int(q["task"]) if q.get("task") else None, write=bool(q.get("write")))


def events(hub: Hub, q: dict) -> dict:
    return {"events": hub.events(int(q.get("after") or 0), _pid(hub, q, must=False), int(q.get("limit") or 200))}


def watch_state(hub: Hub, q: dict) -> dict:
    from tf import watch
    return watch.status(hub)


GET = {"/health": lambda h, q: {"ok": True, "version": __version__}, "/state": state, "/agents": agents, "/usage": usage, "/watch": watch_state,
       "/config": get_config, "/projects": projects, "/events": events, "/report": report,
       "/questions": lambda h, q: {"questions": h.questions(_pid(h, q, must=False))}}
POST = {"/sample": sample, "/inbox": inbox_add, "/stop": stop, "/answer": answer, "/config": set_config,
        "/project": project_set, "/project/new": project_new}

_local = threading.local()


def _hub() -> Hub:
    if not getattr(_local, "hub", None):
        _local.hub = Hub()
    return _local.hub


class Handler(BaseHTTPRequestHandler):
    server_version = "TaskFlow/" + __version__
    token = ""

    def log_message(self, *a):  # quiet
        pass

    def _send(self, code: int, body: dict) -> None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _run(self, table: dict, args: dict) -> None:
        path = urlparse(self.path).path.rstrip("/") or "/"
        fn = table.get(path)
        if not fn:
            return self._send(404, {"error": f"No such address: {path}"})
        if path != "/health" and not (self.token and hmac.compare_digest(self.headers.get("X-TF-Token") or "", self.token)):
            return self._send(403, {"error": "The X-TF-Token header is required (file ~/.taskflow/token)"})
        try:
            self._send(200, fn(_hub(), args))
        except ApiError as e:
            self._send(e.code, {"error": str(e)})
        except Exception as e:
            self._send(500, {"error": f"{type(e).__name__}: {e}"})

    def do_GET(self):
        q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
        self._run(GET, q)

    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
        except ValueError:
            return self._send(400, {"error": "The request body must be JSON"})
        self._run(POST, body if isinstance(body, dict) else {})


class _Server(ThreadingHTTPServer):
    allow_reuse_address = False      # on Windows reuse would let two dispatchers share the port
    daemon_threads = True


def serve(port: int | None = None) -> ThreadingHTTPServer:
    Handler.token = hubmod.api_token()
    srv = _Server(("127.0.0.1", config.load()["dispatcher"]["port"] if port is None else port), Handler)
    return srv


def _scan_loop() -> None:
    """Layer 1 of the observer also runs when no chat does: silence is exactly when it matters (questions re-notified,
    flags for the panel and the watchdog)."""
    from tf import observer
    while True:
        try:
            hub = Hub()
            every = float(config.load()["observer"].get("scan_every_min") or 5)
            for p in hub.projects(include_finished=False):
                root = Path(p["path"])
                if (root / paths.PROJECT_DIR).is_dir():
                    try:
                        observer.scan(hub, root, p["id"], p["name"])
                    except Exception:
                        pass
            hub.close()
        except Exception:
            every = 5
        time.sleep(60 * every)


def main() -> None:
    try:
        srv = serve()
    except OSError:
        return          # already running
    (paths.home() / "dispatcher.pid").write_text(str(os.getpid()), encoding="utf-8")
    threading.Thread(target=_scan_loop, daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
