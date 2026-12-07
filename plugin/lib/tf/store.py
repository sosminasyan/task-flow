"""Project task store: tasks, phases, steps, journal in .project/tf.db.

The database is a cache. Truth that lives in git is the text export:
  .project/state/task-NNNN.json  (full fidelity, one file per task)
  .project/tasks/*.md            (human-readable)
  .project/QUEUE.md              (queue)
Every mutation re-exports the touched task, so after `git revert` the files win
and the database is rebuilt from them on the next open.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

from . import db, paths

MIGRATIONS = [
    """
    CREATE TABLE task(
        id INTEGER PRIMARY KEY, slug TEXT NOT NULL, title TEXT NOT NULL,
        level TEXT NOT NULL DEFAULT 'normal', status TEXT NOT NULL DEFAULT 'queue',
        position REAL NOT NULL DEFAULT 0, summary TEXT DEFAULT '', goal TEXT DEFAULT '',
        approach TEXT DEFAULT '', base_commit TEXT DEFAULT '', stopped_at TEXT DEFAULT '',
        wait_reason TEXT DEFAULT '', created REAL, updated REAL, finished REAL);
    CREATE TABLE phase(task_id INTEGER NOT NULL, n INTEGER NOT NULL, title TEXT NOT NULL,
        PRIMARY KEY(task_id, n));
    CREATE TABLE step(
        id INTEGER PRIMARY KEY, task_id INTEGER NOT NULL, phase INTEGER NOT NULL, n INTEGER NOT NULL,
        title TEXT NOT NULL, brief TEXT NOT NULL DEFAULT '{}', kind TEXT NOT NULL DEFAULT 'code',
        complexity INTEGER NOT NULL DEFAULT 2, risk INTEGER NOT NULL DEFAULT 0,
        is_check INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'todo',
        note TEXT DEFAULT '', updated REAL);
    CREATE INDEX step_task ON step(task_id, phase, n);
    CREATE TABLE journal(id INTEGER PRIMARY KEY, task_id INTEGER, step_id INTEGER,
        ts REAL NOT NULL, kind TEXT NOT NULL DEFAULT 'log', text TEXT NOT NULL);
    CREATE INDEX journal_task ON journal(task_id, id);
    CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT);
    """,
]

LEVELS = ("small", "normal", "complex")
TASK_STATUS = ("queue", "active", "waiting", "done", "cancelled")
STEP_STATUS = ("todo", "doing", "done", "failed", "skipped")
KINDS = ("code", "test", "docs", "config", "refactor", "research", "review", "ops")
LEVEL_TEXT = {"small": "small", "normal": "normal", "complex": "complex"}
STATUS_TEXT = {"queue": "queued", "active": "in progress", "waiting": "stop: waiting for the owner",
               "done": "done", "cancelled": "cancelled"}

# Cyrillic titles still give readable file names: U+0430..U+044F (lowercase a..ya) and U+0451 (yo) are transliterated
_TRANSLIT = dict(zip([chr(c) for c in range(0x430, 0x450)],
                     ["a", "b", "v", "g", "d", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r",
                      "s", "t", "u", "f", "h", "c", "ch", "sh", "sch", "", "y", "", "e", "yu", "ya"]))
_TRANSLIT[chr(0x451)] = "e"


def step_problem(st: dict | str, max_files: int = 5) -> str | None:
    """Why a plan step is not fit for an executor, or None. Check steps ("Check …") need no brief."""
    st = {"title": st} if isinstance(st, str) else (st or {})
    title = str(st.get("title") or "").strip()
    if st.get("is_check") or title.lower().startswith("check"):
        return None
    b = st.get("brief") or {}
    if not isinstance(b, dict):
        return f"\"{title[:60]}\": brief must be an object"
    files = b.get("files") or []
    if isinstance(files, str):
        files = [files]
    if len(files) > max_files:
        return f"\"{title[:60]}\": {len(files)} files (up to {max_files} allowed) — split into steps"
    need = [ru for k, ru in (("do", "do"), ("files", "files"), ("done_when", "done_when"), ("check", "check")) if not b.get(k)]
    if need:
        return f"\"{title[:60]}\": missing " + ", ".join(need)
    return None


def slugify(title: str) -> str:
    s = "".join(_TRANSLIT.get(ch, ch) for ch in title.lower())
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return (s[:48].strip("-")) or "task"


class StoreError(ValueError):
    """A request the store refuses; the message is shown to the model as is."""


class Store:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        if not paths.project_dir(self.root).is_dir():
            raise StoreError(f"Folder {self.root} has no .project/ — it is not a task-flow project")
        self.con = db.connect(paths.project_db(self.root), MIGRATIONS)
        self._sync_from_files()

    def close(self) -> None:
        self.con.close()

    # ---------- tasks ----------
    def create_task(self, title: str, level: str = "normal", summary: str = "", goal: str = "",
                    approach: str = "", phases: list[dict] | None = None, base_commit: str = "") -> int:
        if level not in LEVELS:
            raise StoreError(f"level must be one of {LEVELS}")
        if not title.strip():
            raise StoreError("A task must have a title")
        t = db.now()
        pos = (db.row(self.con, "SELECT COALESCE(MAX(position),0) m FROM task")["m"] or 0) + 1
        cur = self.con.execute(
            "INSERT INTO task(slug,title,level,status,position,summary,goal,approach,base_commit,created,updated)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (slugify(title), title.strip(), level, "queue", pos, summary, goal, approach, base_commit, t, t))
        tid = cur.lastrowid
        if phases:
            self._write_plan(tid, phases)
        self.log(tid, "task created", export=False)
        self._export(tid)
        return tid

    def set_plan(self, task_id: int, phases: list[dict]) -> dict:
        """Replace the plan. Steps already done are kept as they are; the rest is rewritten."""
        self._task(task_id)
        self._write_plan(task_id, phases, keep_done=True)
        self.log(task_id, "plan updated", export=False)
        self._export(task_id)
        return self.progress(task_id)

    def _write_plan(self, task_id: int, phases: list[dict], keep_done: bool = False) -> None:
        if not phases:
            raise StoreError("The plan is empty")
        done = db.rows(self.con, "SELECT * FROM step WHERE task_id=? AND status='done' ORDER BY phase,n",
                       (task_id,)) if keep_done else []
        done_titles = {(d["phase"], d["title"]) for d in done}
        self.con.execute("BEGIN IMMEDIATE")
        try:
            self.con.execute("DELETE FROM step WHERE task_id=? AND status!='done'", (task_id,))
            if not keep_done:
                self.con.execute("DELETE FROM step WHERE task_id=?", (task_id,))
            self.con.execute("DELETE FROM phase WHERE task_id=?", (task_id,))
            for pi, ph in enumerate(phases, 1):
                steps = ph.get("steps") or []
                if not steps:
                    raise StoreError(f"Phase {pi} has no steps")
                self.con.execute("INSERT INTO phase(task_id,n,title) VALUES(?,?,?)",
                                 (task_id, pi, (ph.get("title") or f"Phase {pi}").strip()))
                n = db.row(self.con, "SELECT COALESCE(MAX(n),0) m FROM step WHERE task_id=? AND phase=?",
                           (task_id, pi))["m"]
                for st in steps:
                    st = {"title": st} if isinstance(st, str) else dict(st)
                    title = (st.get("title") or "").strip()
                    if not title:
                        raise StoreError(f"A step without a title in phase {pi}")
                    if (pi, title) in done_titles:
                        continue
                    kind = st.get("kind", "code")
                    if kind not in KINDS:
                        raise StoreError(f"kind \"{kind}\" is unknown; allowed: {', '.join(KINDS)}")
                    cx = int(st.get("complexity", 2))
                    if not 1 <= cx <= 5:
                        raise StoreError("complexity must be from 1 to 5")
                    n += 1
                    is_check = int(bool(st.get("is_check")) or title.lower().startswith("check"))
                    self.con.execute(
                        "INSERT INTO step(task_id,phase,n,title,brief,kind,complexity,risk,is_check,status,updated)"
                        " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (task_id, pi, n, title, json.dumps(st.get("brief") or {}, ensure_ascii=False),
                         kind, cx, int(bool(st.get("risk"))), is_check, "todo", db.now()))
            self.con.execute("COMMIT")
        except Exception:
            self.con.execute("ROLLBACK")
            raise

    def _task(self, task_id: int) -> dict:
        t = db.row(self.con, "SELECT * FROM task WHERE id=?", (task_id,))
        if not t:
            raise StoreError(f"Task #{task_id} does not exist")
        return t

    def set_task(self, task_id: int, **fields) -> dict:
        allowed = {"title", "level", "status", "position", "summary", "goal", "approach",
                   "base_commit", "stopped_at", "wait_reason"}
        bad = set(fields) - allowed
        if bad:
            raise StoreError(f"These fields cannot be changed: {', '.join(sorted(bad))}. Allowed: {', '.join(sorted(allowed))}. "
                             "The task's place in the queue is the position field (1 = first).")
        if "status" in fields and fields["status"] not in TASK_STATUS:
            raise StoreError(f"status must be one of {TASK_STATUS}")
        if "level" in fields and fields["level"] not in LEVELS:
            raise StoreError(f"level must be one of {LEVELS}")
        old = self._task(task_id)
        if not fields:
            return old
        sets = ", ".join(f"{k}=?" for k in fields)
        self.con.execute(f"UPDATE task SET {sets}, updated=? WHERE id=?", (*fields.values(), db.now(), task_id))
        if fields.get("status") == "done" and old["status"] != "done":
            self.con.execute("UPDATE task SET finished=? WHERE id=?", (db.now(), task_id))
            self.log(task_id, "task finished", export=False)
        self._export(task_id)
        return self._task(task_id)

    def finish_task(self, task_id: int, force: bool = False) -> dict:
        left = db.rows(self.con, "SELECT phase,n,title FROM step WHERE task_id=? AND status IN('todo','doing','failed')",
                       (task_id,))
        if left and not force:
            names = "; ".join(f"{s['phase']}.{s['n']} {s['title']}" for s in left[:5])
            raise StoreError(f"Steps not done: {len(left)} ({names}). Finish them, mark them skipped or pass force.")
        return self.set_task(task_id, status="done", stopped_at="done")

    def current_task(self) -> dict | None:
        """The active task, else the first one in the queue."""
        return (db.row(self.con, "SELECT * FROM task WHERE status='active' ORDER BY position LIMIT 1")
                or db.row(self.con, "SELECT * FROM task WHERE status='queue' ORDER BY position LIMIT 1"))

    def queue(self) -> list[dict]:
        out = []
        for t in db.rows(self.con, "SELECT * FROM task WHERE status IN('active','queue','waiting') ORDER BY "
                                    "CASE status WHEN 'active' THEN 0 ELSE 1 END, position"):
            p = self.progress(t["id"])
            out.append({"id": t["id"], "title": t["title"], "level": t["level"], "status": t["status"],
                        "percent": p["percent"], "phase": p["phase"], "phases": p["phases"],
                        "stopped_at": t["stopped_at"], "wait_reason": t["wait_reason"]})
        return out

    def progress(self, task_id: int | None = None) -> dict:
        where, args = ("WHERE task_id=?", (task_id,)) if task_id else \
            ("WHERE task_id IN (SELECT id FROM task WHERE status IN('active','queue','waiting'))", ())
        r = db.row(self.con, f"SELECT COUNT(*) total, SUM(status IN('done','skipped')) done FROM step {where}", args)
        total, done = r["total"] or 0, r["done"] or 0
        out = {"done": done, "total": total, "percent": round(100 * done / total) if total else 0,
               "phase": 0, "phases": 0}
        if task_id:
            out["phases"] = db.row(self.con, "SELECT COUNT(*) c FROM phase WHERE task_id=?", (task_id,))["c"]
            cur = db.row(self.con, "SELECT MIN(phase) p FROM step WHERE task_id=? AND status NOT IN('done','skipped')",
                         (task_id,))["p"]
            out["phase"] = cur or out["phases"]
        return out

    # ---------- steps ----------
    def step(self, step_id: int) -> dict:
        s = db.row(self.con, "SELECT * FROM step WHERE id=?", (step_id,))
        if not s:
            raise StoreError(f"Step #{step_id} does not exist")
        s["brief"] = json.loads(s["brief"] or "{}")
        s["label"] = f"{s['phase']}.{s['n']}"
        return s

    def next_steps(self, task_id: int | None = None, group: bool = False) -> dict:
        """The next step to do. With `group`, also the following steps of the same phase
        that touch other files, so they can run in parallel."""
        t = self._task(task_id) if task_id else self.current_task()
        if not t:
            return {"task": None, "steps": [], "hint": "The queue is empty"}
        todo = db.rows(self.con, "SELECT id FROM step WHERE task_id=? AND status IN('todo','doing','failed') "
                                 "ORDER BY phase,n", (t["id"],))
        if not todo:
            return {"task": {"id": t["id"], "title": t["title"]}, "steps": [],
                    "hint": "All steps are done — finish the task (tf_task action=finish)"}
        first = self.step(todo[0]["id"])
        steps = [first]
        if group and not first["is_check"]:
            used = set(first["brief"].get("files") or [])
            for r in todo[1:]:
                s = self.step(r["id"])
                files = set(s["brief"].get("files") or [])
                if s["phase"] != first["phase"] or s["is_check"] or not files or not used or files & used:
                    break
                steps.append(s)
                used |= files
                if len(steps) >= 4:
                    break
        return {"task": {"id": t["id"], "title": t["title"], "level": t["level"]}, "steps": steps,
                "progress": self.progress(t["id"])}

    def set_step(self, step_id: int, status: str, note: str = "") -> dict:
        if status not in STEP_STATUS:
            raise StoreError(f"status must be one of {STEP_STATUS}")
        s = self.step(step_id)
        self.con.execute("UPDATE step SET status=?, note=?, updated=? WHERE id=?",
                         (status, note or s["note"], db.now(), step_id))
        t = self._task(s["task_id"])
        if status in ("done", "skipped"):
            word = "done" if status == "done" else "skipped"
            self.log(s["task_id"], f"{s['label']} {word}: {s['title']}" + (f" — {note}" if note else ""),
                     step_id=step_id, export=False)
            nxt = db.row(self.con, "SELECT phase,n,title FROM step WHERE task_id=? AND status IN('todo','doing','failed') "
                                   "ORDER BY phase,n LIMIT 1", (s["task_id"],))
            stopped = f"done {s['label']}; next " + (f"{nxt['phase']}.{nxt['n']} {nxt['title']}" if nxt else "finishing the task")
            self.con.execute("UPDATE task SET stopped_at=?, updated=? WHERE id=?", (stopped, db.now(), s["task_id"]))
        elif status == "failed":
            self.log(s["task_id"], f"{s['label']} failed: {note}", step_id=step_id, export=False)
        if t["status"] == "queue" and status in ("doing", "done"):
            self.con.execute("UPDATE task SET status='active' WHERE id=?", (s["task_id"],))
        self._export(s["task_id"])
        out = self.progress(s["task_id"])
        left_in_phase = db.row(self.con, "SELECT COUNT(*) c FROM step WHERE task_id=? AND phase=? AND status NOT IN('done','skipped')",
                               (s["task_id"], s["phase"]))["c"]
        out["phase_done"] = bool(status in ("done", "skipped") and left_in_phase == 0)
        return out

    def add_steps(self, task_id: int, phase: int, steps: list[dict]) -> dict:
        self._task(task_id)
        ph = db.row(self.con, "SELECT * FROM phase WHERE task_id=? AND n=?", (task_id, phase))
        if not ph:
            self.con.execute("INSERT INTO phase(task_id,n,title) VALUES(?,?,?)", (task_id, phase, f"Phase {phase}"))
        n = db.row(self.con, "SELECT COALESCE(MAX(n),0) m FROM step WHERE task_id=? AND phase=?", (task_id, phase))["m"]
        for st in steps:
            st = {"title": st} if isinstance(st, str) else dict(st)
            n += 1
            self.con.execute(
                "INSERT INTO step(task_id,phase,n,title,brief,kind,complexity,risk,is_check,status,updated)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (task_id, phase, n, st["title"].strip(), json.dumps(st.get("brief") or {}, ensure_ascii=False),
                 st.get("kind", "code"), int(st.get("complexity", 2)), int(bool(st.get("risk"))),
                 int(bool(st.get("is_check"))), "todo", db.now()))
        self.log(task_id, f"steps added to phase {phase}: {len(steps)}", export=False)
        self._export(task_id)
        return self.progress(task_id)

    # ---------- journal ----------
    def log(self, task_id: int | None, text: str, kind: str = "log", step_id: int | None = None,
            export: bool = True) -> int:
        cur = self.con.execute("INSERT INTO journal(task_id,step_id,ts,kind,text) VALUES(?,?,?,?,?)",
                               (task_id, step_id, db.now(), kind, text.strip()))
        if export and task_id:
            self._export(task_id)
        return cur.lastrowid

    def journal(self, task_id: int, kinds: tuple[str, ...] | None = None, last: int = 20) -> list[dict]:
        q, args = "SELECT ts,kind,text FROM journal WHERE task_id=?", [task_id]
        if kinds:
            q += f" AND kind IN ({','.join('?' * len(kinds))})"
            args += list(kinds)
        out = db.rows(self.con, q + " ORDER BY id DESC LIMIT ?", (*args, last))
        return [{"at": db.iso(r["ts"]), "kind": r["kind"], "text": r["text"]} for r in reversed(out)]

    def task_view(self, task_id: int, briefs: bool = False) -> dict:
        """A compact view for the model: plan with statuses, no bulk."""
        t = self._task(task_id)
        phases = []
        for ph in db.rows(self.con, "SELECT * FROM phase WHERE task_id=? ORDER BY n", (task_id,)):
            steps = []
            for s in db.rows(self.con, "SELECT * FROM step WHERE task_id=? AND phase=? ORDER BY n", (task_id, ph["n"])):
                item = {"id": s["id"], "n": f"{s['phase']}.{s['n']}", "title": s["title"], "status": s["status"]}
                if briefs:
                    item.update(kind=s["kind"], complexity=s["complexity"], risk=s["risk"],
                                brief=json.loads(s["brief"] or "{}"))
                steps.append(item)
            phases.append({"n": ph["n"], "title": ph["title"], "steps": steps})
        return {"id": t["id"], "title": t["title"], "level": t["level"], "status": t["status"],
                "summary": t["summary"], "goal": t["goal"], "approach": t["approach"],
                "base_commit": t["base_commit"], "stopped_at": t["stopped_at"], "wait_reason": t["wait_reason"],
                "progress": self.progress(task_id), "phases": phases}

    # ---------- export / import ----------
    def _state_file(self, task_id: int) -> Path:
        return paths.state_dir(self.root) / f"task-{task_id:04d}.json"

    def _dump(self, task_id: int) -> dict:
        return {
            "format": 1,
            "task": self._task(task_id),
            "phases": db.rows(self.con, "SELECT n,title FROM phase WHERE task_id=? ORDER BY n", (task_id,)),
            "steps": db.rows(self.con, "SELECT * FROM step WHERE task_id=? ORDER BY phase,n", (task_id,)),
            "journal": db.rows(self.con, "SELECT step_id,ts,kind,text FROM journal WHERE task_id=? ORDER BY id", (task_id,)),
        }

    def _export(self, task_id: int) -> None:
        data = self._dump(task_id)
        _write(self._state_file(task_id), json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
        self._export_md(data)
        self._export_queue()
        self._remember_hash()

    def _md_path(self, t: dict) -> Path:
        d = paths.project_dir(self.root) / "tasks"
        d.mkdir(exist_ok=True)
        base = f"{time.strftime('%Y-%m-%d', time.localtime(t['created']))}_{t['id']:04d}-{t['slug']}.md"
        plain, done = d / base, d / ("DONE_" + base)
        if t["status"] in ("done", "cancelled"):
            plain.unlink(missing_ok=True)
            return done
        done.unlink(missing_ok=True)
        return plain

    def _export_md(self, data: dict) -> None:
        t = data["task"]
        L = [f"# {t['title']}",
             f"Status: {STATUS_TEXT.get(t['status'], t['status'])} | Level: {LEVEL_TEXT.get(t['level'], t['level'])} | "
             f"Created: {time.strftime('%Y-%m-%d', time.localtime(t['created']))} | # {t['id']}",
             f"Point before task: {t['base_commit'] or '—'}",
             f"Stopped at: {t['stopped_at'] or '—'}", "",
             "> This file is generated from the task store. Change it through the tf_* tools.", ""]
        if t["summary"]:
            L += ["## Summary", t["summary"], ""]
        if t["goal"]:
            L += ["## Task", t["goal"], ""]
        if t["approach"]:
            L += ["## Approach", t["approach"], ""]
        notes = [j for j in data["journal"] if j["kind"] in ("addendum", "decision")]
        for kind, head in (("addendum", "## User addenda"), ("decision", "## Decisions made without asking")):
            part = [j for j in notes if j["kind"] == kind]
            if part:
                L += [head] + [f"- {db.iso(j['ts'])}: {j['text']}" for j in part] + [""]
        L.append("## Plan")
        mark = {"done": "x", "skipped": "-", "failed": "!", "doing": "~"}
        for ph in data["phases"]:
            L.append(f"### Phase {ph['n']} — {ph['title']}")
            for s in data["steps"]:
                if s["phase"] == ph["n"]:
                    L.append(f"- [{mark.get(s['status'], ' ')}] {s['phase']}.{s['n']} {s['title']}"
                             + (f" — {s['note']}" if s["note"] else ""))
        L += ["", "## Journal"] + [f"- {db.iso(j['ts'])}: {j['text']}" for j in data["journal"] if j["kind"] in ("log", "lesson")]
        _write(self._md_path(t), "\n".join(L) + "\n")

    def _export_queue(self) -> None:
        L = [f"# TASK QUEUE | Updated: {db.iso()}",
             "> Generated from the task store (tf_*).", ""]
        q = self.queue()
        for i, t in enumerate(q, 1):
            tail = f" — {t['wait_reason']}" if t["status"] == "waiting" and t["wait_reason"] else ""
            ph = f" — phase {t['phase']} of {t['phases']}" if t["phases"] else ""
            L.append(f"{i}. [{STATUS_TEXT[t['status']]}] {t['title']} — {LEVEL_TEXT.get(t['level'], t['level'])}"
                     f" — #{t['id']}{ph} — {t['percent']}%{tail}")
        if not q:
            L.append("Queue is empty.")
        _write(paths.project_dir(self.root) / "QUEUE.md", "\n".join(L) + "\n")

    def _files_hash(self) -> str:
        h = hashlib.sha256()
        for f in sorted(paths.state_dir(self.root).glob("task-*.json")):
            h.update(f.name.encode())
            h.update(f.read_bytes().replace(b"\r\n", b"\n"))
        return h.hexdigest()

    def _remember_hash(self) -> None:
        self.con.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('export_hash',?)", (self._files_hash(),))

    def _sync_from_files(self) -> None:
        """If the exported files differ from what this database last wrote (git revert,
        fresh clone, deleted db), rebuild the database from the files."""
        files = sorted(paths.state_dir(self.root).glob("task-*.json"))
        saved = db.row(self.con, "SELECT v FROM meta WHERE k='export_hash'")
        if not files:
            return
        if saved and saved["v"] == self._files_hash():
            return
        self.con.execute("BEGIN IMMEDIATE")
        try:
            for tbl in ("task", "phase", "step", "journal"):
                self.con.execute(f"DELETE FROM {tbl}")
            for f in files:
                d = json.loads(f.read_text(encoding="utf-8"))
                t = d["task"]
                self.con.execute(f"INSERT INTO task({','.join(t)}) VALUES({','.join('?' * len(t))})", list(t.values()))
                for ph in d["phases"]:
                    self.con.execute("INSERT INTO phase(task_id,n,title) VALUES(?,?,?)", (t["id"], ph["n"], ph["title"]))
                for s in d["steps"]:
                    self.con.execute(f"INSERT INTO step({','.join(s)}) VALUES({','.join('?' * len(s))})", list(s.values()))
                for j in d["journal"]:
                    self.con.execute("INSERT INTO journal(task_id,step_id,ts,kind,text) VALUES(?,?,?,?,?)",
                                     (t["id"], j["step_id"], j["ts"], j["kind"], j["text"]))
            self.con.execute("COMMIT")
        except Exception:
            self.con.execute("ROLLBACK")
            raise
        self._remember_hash()


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(path)
