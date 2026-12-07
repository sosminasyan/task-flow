"""Global state in ~/.taskflow/tf.db: projects, sessions, events, inbox, questions, flags.

Hooks, the MCP server and the dispatcher all open this database directly (WAL),
so nothing depends on the dispatcher being alive.
"""
from __future__ import annotations

import json
import secrets
import sqlite3
from pathlib import Path

from . import db, paths

MIGRATIONS = [
    """
    CREATE TABLE project(id TEXT PRIMARY KEY, name TEXT NOT NULL, path TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'active', priority TEXT NOT NULL DEFAULT 'low', created REAL, seen REAL);
    CREATE TABLE session(id TEXT PRIMARY KEY, project_id TEXT, started REAL, seen REAL,
        transcript TEXT DEFAULT '', tr_offset INTEGER DEFAULT 0, mode TEXT DEFAULT '', working INTEGER DEFAULT 0);
    CREATE TABLE event(id INTEGER PRIMARY KEY, ts REAL NOT NULL, project_id TEXT, kind TEXT NOT NULL, data TEXT DEFAULT '{}');
    CREATE INDEX event_project ON event(project_id, id);
    CREATE TABLE inbox(id INTEGER PRIMARY KEY, ts REAL NOT NULL, project_id TEXT NOT NULL,
        kind TEXT NOT NULL DEFAULT 'addendum', text TEXT NOT NULL, short TEXT DEFAULT '',
        status TEXT NOT NULL DEFAULT 'new', delivered REAL);
    CREATE TABLE question(id INTEGER PRIMARY KEY, ts REAL NOT NULL, project_id TEXT NOT NULL, task_id INTEGER,
        text TEXT NOT NULL, options TEXT DEFAULT '[]', model_can_decide INTEGER DEFAULT 1,
        status TEXT NOT NULL DEFAULT 'open', answer TEXT DEFAULT '', answered REAL, delivered REAL);
    CREATE TABLE flag(project_id TEXT NOT NULL, name TEXT NOT NULL, value TEXT DEFAULT '', ts REAL,
        PRIMARY KEY(project_id, name));
    CREATE TABLE ticket(id TEXT PRIMARY KEY, ts REAL NOT NULL, project_id TEXT, task_id INTEGER, step_id INTEGER,
        role TEXT NOT NULL, cls TEXT DEFAULT '', kind TEXT DEFAULT '', rung INTEGER DEFAULT -1,
        model TEXT NOT NULL, effort TEXT, slot TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open',
        cost REAL DEFAULT 0, tokens INTEGER DEFAULT 0, duration REAL DEFAULT 0, note TEXT DEFAULT '',
        agent_id TEXT DEFAULT '', closed REAL);
    CREATE INDEX ticket_step ON ticket(project_id, step_id);
    CREATE TABLE usage(id INTEGER PRIMARY KEY, ts REAL NOT NULL, project_id TEXT, session_id TEXT, task_id INTEGER,
        role TEXT DEFAULT '', model TEXT DEFAULT '', ticket_id TEXT DEFAULT '',
        t_in INTEGER DEFAULT 0, t_out INTEGER DEFAULT 0, t_cr INTEGER DEFAULT 0, t_cw INTEGER DEFAULT 0,
        cost REAL DEFAULT 0, source TEXT DEFAULT '');
    CREATE INDEX usage_project ON usage(project_id, ts);
    CREATE TABLE limit_sample(ts REAL NOT NULL, kind TEXT NOT NULL, percent REAL NOT NULL, resets_at TEXT DEFAULT '');
    CREATE INDEX limit_kind ON limit_sample(kind, ts);
    CREATE TABLE context_sample(ts REAL NOT NULL, project_id TEXT, session_id TEXT, tokens INTEGER, age REAL);
    CREATE INDEX context_session ON context_sample(session_id, ts);
    CREATE TABLE lesson(id INTEGER PRIMARY KEY, ts REAL NOT NULL, scope TEXT DEFAULT 'global', text TEXT NOT NULL);
    CREATE TABLE kv(k TEXT PRIMARY KEY, v TEXT);
    """,
]

PRIORITIES = ("low", "mid", "high")


def open_db() -> sqlite3.Connection:
    return db.connect(paths.global_db(), MIGRATIONS)


def api_token() -> str:
    """Shared secret for the local HTTP API (stops random web pages from posting to it)."""
    f = paths.token_file()
    if f.exists():
        t = f.read_text(encoding="utf-8").strip()
        if t:
            return t
    t = secrets.token_hex(16)
    f.write_text(t, encoding="utf-8")
    return t


class Hub:
    def __init__(self, con: sqlite3.Connection | None = None):
        self.con = con or open_db()

    def close(self) -> None:
        self.con.close()

    # ---------- kv ----------
    def get(self, k: str, default=None):
        r = db.row(self.con, "SELECT v FROM kv WHERE k=?", (k,))
        return json.loads(r["v"]) if r else default

    def put(self, k: str, v) -> None:
        self.con.execute("INSERT OR REPLACE INTO kv(k,v) VALUES(?,?)", (k, json.dumps(v, ensure_ascii=False)))

    # ---------- projects ----------
    def register_project(self, root: Path, name: str | None = None) -> dict:
        """Find or create the project of this folder. A new chat is never a new project."""
        root = Path(root).resolve()
        pid = paths.project_id(root)
        p = db.row(self.con, "SELECT * FROM project WHERE id=?", (pid,))
        t = db.now()
        if p:
            self.con.execute("UPDATE project SET path=?, seen=? WHERE id=?", (str(root), t, pid))
            if name and name != p["name"]:
                self.con.execute("UPDATE project SET name=? WHERE id=?", (name, pid))
        else:
            self.con.execute("INSERT INTO project(id,name,path,created,seen) VALUES(?,?,?,?,?)",
                             (pid, name or _passport_name(root) or root.name, str(root), t, t))
            self.event(pid, "project.new", {"path": str(root)})
        return db.row(self.con, "SELECT * FROM project WHERE id=?", (pid,))

    def project(self, pid: str) -> dict | None:
        return db.row(self.con, "SELECT * FROM project WHERE id=?", (pid,))

    def projects(self, include_finished: bool = True) -> list[dict]:
        q = "SELECT * FROM project" + ("" if include_finished else " WHERE status='active'")
        return db.rows(self.con, q + " ORDER BY CASE priority WHEN 'high' THEN 0 WHEN 'mid' THEN 1 ELSE 2 END, seen DESC")

    def set_project(self, pid: str, status: str | None = None, priority: str | None = None, name: str | None = None) -> dict:
        if not self.project(pid):
            raise ValueError(f"Project {pid} does not exist")
        if status:
            if status not in ("active", "finished"):
                raise ValueError("status: active or finished")
            self.con.execute("UPDATE project SET status=? WHERE id=?", (status, pid))
            self.event(pid, "project." + status, {})
        if priority:
            if priority not in PRIORITIES:
                raise ValueError(f"priority: {PRIORITIES}")
            self.con.execute("UPDATE project SET priority=? WHERE id=?", (priority, pid))
        if name:
            self.con.execute("UPDATE project SET name=? WHERE id=?", (name, pid))
        return self.project(pid)

    # ---------- sessions ----------
    def touch_session(self, sid: str, pid: str | None, transcript: str = "", mode: str | None = None,
                      working: bool | None = None) -> dict:
        t = db.now()
        s = db.row(self.con, "SELECT * FROM session WHERE id=?", (sid,))
        if not s:
            self.con.execute("INSERT INTO session(id,project_id,started,seen,transcript) VALUES(?,?,?,?,?)",
                             (sid, pid, t, t, transcript))
        else:
            self.con.execute("UPDATE session SET seen=?, project_id=COALESCE(?,project_id), "
                             "transcript=CASE WHEN ?!='' THEN ? ELSE transcript END WHERE id=?",
                             (t, pid, transcript, transcript, sid))
        if mode is not None:
            self.con.execute("UPDATE session SET mode=? WHERE id=?", (mode, sid))
        if working is not None:
            self.con.execute("UPDATE session SET working=? WHERE id=?", (int(working), sid))
        return db.row(self.con, "SELECT * FROM session WHERE id=?", (sid,))

    def session(self, sid: str) -> dict | None:
        return db.row(self.con, "SELECT * FROM session WHERE id=?", (sid,))

    def is_working(self, pid: str, fresh_sec: int = 900) -> bool:
        r = db.row(self.con, "SELECT COUNT(*) c FROM session WHERE project_id=? AND working=1 AND seen>?",
                   (pid, db.now() - fresh_sec))
        return bool(r["c"])

    # ---------- events ----------
    def event(self, pid: str | None, kind: str, data: dict | None = None) -> int:
        cur = self.con.execute("INSERT INTO event(ts,project_id,kind,data) VALUES(?,?,?,?)",
                               (db.now(), pid, kind, json.dumps(data or {}, ensure_ascii=False)))
        return cur.lastrowid

    def events(self, after: int = 0, pid: str | None = None, limit: int = 200) -> list[dict]:
        q, args = "SELECT * FROM event WHERE id>?", [after]
        if pid:
            q += " AND (project_id=? OR project_id IS NULL)"
            args.append(pid)
        out = db.rows(self.con, q + " ORDER BY id LIMIT ?", (*args, limit))
        for e in out:
            e["data"] = json.loads(e["data"] or "{}")
        return out

    # ---------- flags (stop, context) ----------
    def set_flag(self, pid: str, name: str, value: str = "1") -> None:
        self.con.execute("INSERT OR REPLACE INTO flag(project_id,name,value,ts) VALUES(?,?,?,?)",
                         (pid, name, value, db.now()))

    def flag(self, pid: str, name: str) -> str | None:
        r = db.row(self.con, "SELECT value FROM flag WHERE project_id=? AND name=?", (pid, name))
        return r["value"] if r else None

    def clear_flag(self, pid: str, name: str) -> None:
        self.con.execute("DELETE FROM flag WHERE project_id=? AND name=?", (pid, name))

    # ---------- inbox: additions from the owner while work is running ----------
    def add_inbox(self, pid: str, text: str, kind: str = "addendum", short: str = "") -> int:
        cur = self.con.execute("INSERT INTO inbox(ts,project_id,kind,text,short) VALUES(?,?,?,?,?)",
                               (db.now(), pid, kind, text.strip(), short.strip()))
        self.event(pid, "inbox.new", {"id": cur.lastrowid, "kind": kind})
        return cur.lastrowid

    def set_inbox_short(self, item_id: int, short: str) -> None:
        self.con.execute("UPDATE inbox SET short=? WHERE id=?", (short.strip(), item_id))

    def pending_inbox(self, pid: str, mark: bool = False) -> list[dict]:
        out = db.rows(self.con, "SELECT * FROM inbox WHERE project_id=? AND status='new' ORDER BY id", (pid,))
        if mark and out:
            self.con.execute(f"UPDATE inbox SET status='delivered', delivered=? WHERE id IN ({','.join('?' * len(out))})",
                             (db.now(), *[i["id"] for i in out]))
        return out

    def close_inbox(self, item_id: int) -> None:
        self.con.execute("UPDATE inbox SET status='applied' WHERE id=?", (item_id,))

    def inbox(self, pid: str, last: int = 30) -> list[dict]:
        return db.rows(self.con, "SELECT * FROM inbox WHERE project_id=? ORDER BY id DESC LIMIT ?", (pid, last))

    # ---------- questions to the owner that do not stop the work ----------
    def ask(self, pid: str, text: str, options: list[str] | None = None, task_id: int | None = None,
            model_can_decide: bool = True) -> int:
        cur = self.con.execute(
            "INSERT INTO question(ts,project_id,task_id,text,options,model_can_decide) VALUES(?,?,?,?,?,?)",
            (db.now(), pid, task_id, text.strip(), json.dumps(options or [], ensure_ascii=False), int(model_can_decide)))
        self.event(pid, "question.new", {"id": cur.lastrowid, "text": text[:200]})
        return cur.lastrowid

    def answer(self, qid: int, text: str, by: str = "owner") -> dict:
        q = db.row(self.con, "SELECT * FROM question WHERE id=?", (qid,))
        if not q:
            raise ValueError(f"Question #{qid} does not exist")
        self.con.execute("UPDATE question SET status=?, answer=?, answered=? WHERE id=?",
                         ("answered" if by == "owner" else "arbiter", text.strip(), db.now(), qid))
        self.event(q["project_id"], "question.answered", {"id": qid, "by": by})
        return db.row(self.con, "SELECT * FROM question WHERE id=?", (qid,))

    def questions(self, pid: str | None = None, status: str | None = "open") -> list[dict]:
        q, args = "SELECT * FROM question WHERE 1=1", []
        if pid:
            q += " AND project_id=?"
            args.append(pid)
        if status:
            q += " AND status=?"
            args.append(status)
        out = db.rows(self.con, q + " ORDER BY id", args)
        for r in out:
            r["options"] = json.loads(r["options"] or "[]")
            r["age_min"] = round((db.now() - r["ts"]) / 60)
        return out

    def fresh_answers(self, pid: str, mark: bool = False) -> list[dict]:
        """Answers the orchestrator has not seen yet."""
        out = db.rows(self.con, "SELECT * FROM question WHERE project_id=? AND status IN('answered','arbiter') "
                                "AND delivered IS NULL ORDER BY id", (pid,))
        if mark and out:
            self.con.execute(f"UPDATE question SET delivered=? WHERE id IN ({','.join('?' * len(out))})",
                             (db.now(), *[q["id"] for q in out]))
        return out

    def overdue_questions(self, pid: str, after_min: int) -> list[dict]:
        return [q for q in self.questions(pid) if q["model_can_decide"] and q["age_min"] >= after_min]

    # ---------- lessons ----------
    def add_lesson(self, text: str, scope: str = "global") -> int:
        return self.con.execute("INSERT INTO lesson(ts,scope,text) VALUES(?,?,?)", (db.now(), scope, text.strip())).lastrowid

    def lessons(self, scope: str | None = None, last: int = 30) -> list[dict]:
        q, args = "SELECT * FROM lesson", []
        if scope:
            q += " WHERE scope IN ('global', ?)"
            args.append(scope)
        return list(reversed(db.rows(self.con, q + " ORDER BY id DESC LIMIT ?", (*args, last))))


def _passport_name(root: Path) -> str | None:
    f = paths.project_dir(root) / "PASSPORT.md"
    try:
        first = f.read_text(encoding="utf-8").splitlines()[0]
    except (OSError, IndexError):
        return None
    if first.upper().startswith("# PASSPORT:"):
        return first.split(":", 1)[1].strip() or None
    return None
