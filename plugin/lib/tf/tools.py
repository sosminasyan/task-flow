"""The tools the model works through (served by mcp_server.py).

Each handler takes (ctx, args) and returns a plain dict. Handlers raise ToolError
with a message for the model when a request cannot be done.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

from . import checks, config, ctxpack, gitx, guardian, intake, migrate, nemotron, notify, paths, routing
from .hub import Hub
from .store import Store, StoreError
from .usage import Usage


class ToolError(Exception):
    pass


class Ctx:
    """What a tool call acts on: the project of the current folder and the shared hub."""

    def __init__(self, cwd: str | None = None):
        self.cwd = cwd or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
        self.hub = Hub()
        self._store: Store | None = None

    def root(self, args: dict | None = None, must: bool = True) -> Path | None:
        r = paths.find_project_root((args or {}).get("project") or self.cwd)
        if not r and must:
            raise ToolError("This folder has no task-flow project (.project/). Create one: tf_project action=init name=<name>.")
        return r

    def store(self, args: dict | None = None) -> Store:
        root = self.root(args)
        if self._store is None or self._store.root != root:
            if migrate.needs_migration(root):
                migrate.migrate(root)
            self._store = Store(root)
        return self._store

    def pid(self, args: dict | None = None) -> str:
        return self.hub.register_project(self.root(args))["id"]


def _obj(kind: str, **props) -> dict:
    return {"type": kind, **props}


S = lambda d="": _obj("string", description=d)          # noqa: E731
I = lambda d="": _obj("integer", description=d)         # noqa: E731
B = lambda d="": _obj("boolean", description=d)         # noqa: E731
STEP = _obj("object", properties={
    "title": S("what to do, in one line"), "kind": S("code|test|docs|config|refactor|research|review|ops"),
    "complexity": I("1–5: 1–2 simple, 3 medium, 4–5 hard"), "risk": B("data, money, security, migrations, server"),
    "brief": _obj("object", description="description for the executor", properties={
        "do": S("what exactly to do"), "files": _obj("array", items=S(), description="which files to change or create"),
        "done_when": S("the done criterion"), "check": S("the check command"),
        "dont_touch": _obj("array", items=S(), description="what not to touch")})}, required=["title"])
PHASES = _obj("array", description="plan phases", items=_obj("object", properties={
    "title": S("the working result of the phase"), "steps": _obj("array", items=STEP)}, required=["title", "steps"]))

TOOLS: dict[str, dict] = {}


def _touch(ctx: "Ctx", a: dict) -> None:
    """Note that the orchestrator works on the queue in this turn: the stop guard reads it
    to tell "answered a question" from "started a task and dropped it"."""
    from . import db
    try:
        ctx.hub.put(f"work_touch:{ctx.pid(a)}", db.now())
    except Exception:
        pass


def tool(name: str, desc: str, props: dict | None = None, required: list[str] | None = None):
    def deco(fn):
        TOOLS[name] = {"fn": fn, "description": desc,
                       "inputSchema": {"type": "object", "properties": props or {}, "required": required or []}}
        return fn
    return deco


# ---------- status ----------
@tool("tf_status", "Project state at a glance: current task, where work stopped, the queue, new addenda and answers "
                   "from the owner, the stop flag, whether it is time to call the analyst. Call it at the start of work and after context compaction.")
def tf_status(ctx: Ctx, a: dict) -> dict:
    root = ctx.root(a, must=False)
    if not root:
        return {"project": None, "hint": "No .project/ — tf_project action=init if this is a new project."}
    st = ctx.store(a)
    pid = ctx.pid(a)
    cur = st.current_task()
    out: dict = {"project": {"id": pid, "name": ctx.hub.project(pid)["name"], "root": str(root)},
                 "queue": st.queue(), "progress_all": st.progress()["percent"]}
    if cur:
        nxt = st.next_steps(cur["id"])
        out["current"] = {"id": cur["id"], "title": cur["title"], "level": cur["level"], "status": cur["status"],
                          "stopped_at": cur["stopped_at"], "progress": st.progress(cur["id"]),
                          "next_step": ({"id": nxt["steps"][0]["id"], "n": nxt["steps"][0]["label"], "title": nxt["steps"][0]["title"]}
                                        if nxt["steps"] else None)}
    inbox = ctx.hub.pending_inbox(pid, mark=True)
    if inbox:
        out["inbox"] = [{"id": i["id"], "kind": i["kind"], "text": i["short"] or i["text"]} for i in inbox]
    ans = ctx.hub.fresh_answers(pid, mark=True)
    if ans:
        out["answers"] = [{"question": q["text"], "answer": q["answer"], "by": "owner" if q["status"] == "answered" else "arbiter"} for q in ans]
    cfg = config.load()
    overdue = ctx.hub.overdue_questions(pid, cfg["questions"]["arbiter_after_min"])
    if overdue:
        out["questions_for_arbiter"] = [{"id": q["id"], "text": q["text"], "waiting_min": q["age_min"]} for q in overdue]
    waiting = [q for q in ctx.hub.questions(pid) if q not in overdue]
    if waiting:
        out["questions_open"] = len(waiting)
    if ctx.hub.flag(pid, "stop"):
        out["STOP"] = "The owner pressed Stop: finish the current step, save (tf_save) and stop. Do not start anything new."
    from . import observer
    lw = observer.limit_wait(ctx.hub)
    if lw:
        out["limit_wait"] = f"5-hour limit {lw.get('percent')}% — do not launch new agents until {lw.get('until') or 'the reset'}; the watchman will resume the work by itself."
    sc = ctx.hub.get(f"scan:{pid}")
    if isinstance(sc, dict) and sc.get("flags"):
        out["observer_flags"] = [observer.FLAG_TEXT.get(f, f) for f in sc["flags"]]
    stale = checks.memory_freshness(root)
    if stale:
        out["stale_memory"] = stale[:5]
    g = guardian.status(pid)
    out["backups"] = "backup guard not installed" if not g["installed"] else ("running" if g.get("alive") else "backup guard not responding")
    return out


# ---------- tasks ----------
def plan_problems(steps: list) -> list[str]:
    """A step is one logical change an executor can finish in 20–30 model calls: at most `plan.max_files` files,
    and it says what to do, which files, when it is done and how to check it. Check steps ("Check …") are exempt."""
    from .store import step_problem
    limit = int(config.load().get("plan", {}).get("max_files") or 5)
    return [p for p in (step_problem(st, limit) for st in steps or []) if p]


def _plan_gate(phases: list | None = None, steps: list | None = None) -> None:
    all_steps = [st for ph in phases or [] for st in (ph.get("steps") or [])] + list(steps or [])
    bad = plan_problems(all_steps)
    if bad:
        raise ToolError("Plan not accepted — split into steps: " + " | ".join(bad[:8]) + (f" | and {len(bad) - 8} more" if len(bad) > 8 else "")
                        + ". A step is one logical change: up to 5 files, with brief.do, brief.files, brief.done_when and brief.check "
                        "(the check command; if a command cannot check it — \"manually: what to look at\").")


@tool("tf_task", "Tasks in the store. action: create (a new task, optionally with a plan) | plan (replace the unfinished part of the plan) | "
                 "add_steps | view (plan with statuses) | update (task fields, incl. status=waiting + wait_reason) | finish | queue. "
                 "Every step (except \"Check …\") has up to 5 files and a brief: do, files, done_when, check; otherwise the plan is refused.",
      {"action": S("create|plan|add_steps|view|update|finish|queue"), "task_id": I(), "title": S(), "level": S("small|normal|complex"),
       "summary": S("summary of the owner's words"), "goal": S("the task and \"Done when\""), "approach": S("options, choice, critique, result"),
       "phases": PHASES, "phase": I("phase number for add_steps"), "steps": _obj("array", items=STEP),
       "fields": _obj("object", description="for update"), "briefs": B("view: show the step descriptions"), "force": B()},
      ["action"])
def tf_task(ctx: Ctx, a: dict) -> dict:
    st, act = ctx.store(a), a["action"]
    if act in ("create", "plan", "add_steps"):
        _touch(ctx, a)
        _plan_gate(a.get("phases") if act != "add_steps" else None, a.get("steps") if act == "add_steps" else None)
    if act == "create":
        root = ctx.root(a)
        tid = st.create_task(a.get("title", ""), a.get("level", "normal"), a.get("summary", ""), a.get("goal", ""),
                             a.get("approach", ""), a.get("phases"), base_commit=gitx.head(root) if gitx.is_repo(root) else "")
        ctx.hub.event(ctx.pid(a), "task.new", {"task": tid, "title": a.get("title", "")})
        return {"task_id": tid, "progress": st.progress(tid), "file": ".project/tasks/ (generated automatically)"}
    if act == "queue":
        return {"queue": st.queue()}
    tid = a.get("task_id") or (st.current_task() or {}).get("id")
    if not tid:
        raise ToolError("No current task — give task_id.")
    if act == "plan":
        return {"task_id": tid, **st.set_plan(tid, a.get("phases") or [])}
    if act == "add_steps":
        return {"task_id": tid, **st.add_steps(tid, int(a.get("phase") or 1), a.get("steps") or [])}
    if act == "view":
        return st.task_view(tid, briefs=bool(a.get("briefs")))
    if act == "update":
        t = st.set_task(tid, **(a.get("fields") or {}))
        return {"task_id": tid, "status": t["status"], "stopped_at": t["stopped_at"]}
    if act == "finish":
        t = st.finish_task(tid, force=bool(a.get("force")))
        pid = ctx.pid(a)
        pct = Usage(ctx.hub).task_percent(pid, tid)
        ctx.hub.event(pid, "task.done", {"task": tid, "title": t["title"], "limit_percent": pct})
        nxt = st.current_task()
        return {"task_id": tid, "done": True, "weekly_limit_percent_estimate": pct,
                "next_task": {"id": nxt["id"], "title": nxt["title"]} if nxt else None}
    raise ToolError("action: create|plan|add_steps|view|update|finish|queue")


@tool("tf_next", "The next plan step with its description. group=true — together with the neighbouring steps of the same phase that share no files "
                 "(they can go to executors in parallel).", {"task_id": I(), "group": B()})
def tf_next(ctx: Ctx, a: dict) -> dict:
    _touch(ctx, a)
    return ctx.store(a).next_steps(a.get("task_id"), group=bool(a.get("group")))


@tool("tf_step", "Mark a step the orchestrator did itself or skips: status done|skipped|failed|doing, note — what was done and how it was checked.",
      {"step_id": I(), "status": S("done|skipped|failed|doing"), "note": S()}, ["step_id", "status"])
def tf_step(ctx: Ctx, a: dict) -> dict:
    _touch(ctx, a)
    pid = ctx.pid(a)
    out = ctx.store(a).set_step(int(a["step_id"]), a["status"], a.get("note", ""))
    ctx.hub.event(pid, "progress", {"percent": out["percent"], "step": a["step_id"], "status": a["status"]})
    if a["status"] == "done" and not _checked(ctx, pid, int(a["step_id"])) and not _no_check_reason(a.get("note", "")):
        ctx.hub.event(pid, "step.unchecked", {"step": a["step_id"]})
        out["warning"] = "Step closed without tf_check — the observer will note it. Next time check it (tf_check step_id=…) or write in note \"check not possible: <reason>\"."
    return out


def _checked(ctx: Ctx, pid: str, step_id: int, after: float = 0) -> bool:
    r = ctx.hub.get(f"check:{pid}:{step_id}")
    return isinstance(r, dict) and bool(r.get("ok")) and bool(r.get("ran")) and float(r.get("ts") or 0) >= after


def _no_check_reason(note: str) -> bool:
    import re as _re
    m = _re.search(r"check\s+not\s+possible\s*[:—-]\s*(.{10,})", note or "", _re.I)
    return bool(m)


# ---------- dispatch: who does it, with what model ----------
ROLE_AGENT = {k: v for k, v in routing.ROLE_AGENT.items() if k != "observer"}


def _limit_gate(ctx: Ctx, pid: str) -> None:
    """No new agent when the 5-hour limit is nearly spent: write down when it resets, the watchdog carries on then."""
    from . import db
    from .usage import Usage
    cfg = config.load()
    lim = Usage(ctx.hub, cfg).limits().get("five_hour")
    stop_at = float(cfg.get("limits", {}).get("five_hour_stop") or 90)
    max_age = float(cfg.get("limits", {}).get("sample_max_age_min") or 30)
    if not lim or lim.get("age_min", 999) > max_age or float(lim.get("percent") or 0) < stop_at:
        return          # no fresh figure from the app: no guessing (see the decision log), the work goes on
    until_ts, until = 0.0, ""
    try:
        import datetime as _dt
        r = _dt.datetime.fromisoformat(str(lim.get("resets_at") or "").replace("Z", "+00:00"))
        until_ts, until = r.timestamp(), r.astimezone().strftime("%H:%M")
    except ValueError:
        pass
    first = not ctx.hub.get("limit_wait")
    ctx.hub.put("limit_wait", {"percent": round(float(lim["percent"])), "until": until, "until_ts": until_ts, "ts": db.now(), "project": pid})
    if first:
        ctx.hub.event(pid, "limit.wait", {"percent": lim["percent"], "until": until})
        notify.owner(ctx.hub, pid, "limit", f"5-hour limit {round(float(lim['percent']))}%. Not launching new agents; will resume after the reset"
                     + (f" at {until}." if until else "."))
    raise ToolError(f"The 5-hour limit is already {round(float(lim['percent']))}% (threshold {round(stop_at)}%): do not launch new agents. "
                    + (f"Reset at {until}. " if until else "") + "Save the work (tf_save), end the turn with one line \"waiting for the limit reset\" — "
                    "the watchman will resume by itself after the reset.")


@tool("tf_dispatch", "Before every agent launch. Picks the model and effort (routing by profile and statistics), issues a ticket and "
                     "the ready assignment text. An executor needs step_id: the step description is checked for completeness and the "
                     "context collected by script is attached. Then call Agent with exactly the returned subagent_type, model, effort and prompt "
                     "(you may append your own text below the prompt). After the agent answers — tf_result. researcher — any web search "
                     "(the orchestrator does not run a big search itself).",
      {"role": S("executor|reviewer|final_reviewer|critic|architect|arbiter|summarizer|analyst|scout|researcher"), "step_id": I(),
       "task": S("for roles without a step: what is needed from the agent"), "task_id": I()}, ["role"])
def tf_dispatch(ctx: Ctx, a: dict) -> dict:
    role = a["role"]
    if role not in ROLE_AGENT:
        raise ToolError(f"There is no role \"{role}\". Available: {', '.join(ROLE_AGENT)}")
    st, pid, root = ctx.store(a), ctx.pid(a), ctx.root(a)
    if role in ("executor", "reviewer", "final_reviewer", "architect", "critic"):
        _touch(ctx, a)
    if ctx.hub.flag(pid, "stop"):
        raise ToolError("The owner pressed Stop: do not launch new agents. Finish the current step, tf_save, report briefly and stop.")
    _limit_gate(ctx, pid)
    if not a.get("task_id"):
        a = {**a, "task_id": (st.current_task() or {}).get("id")}
    router = routing.Router(ctx.hub)
    step = None
    lines: list[str] = []
    if role == "executor":
        if not a.get("step_id"):
            raise ToolError("An executor needs step_id (a plan step). Do a couple-of-lines trifle yourself and mark it with tf_step.")
        step = st.step(int(a["step_id"]))
        brief = step["brief"]
        bad = plan_problems([{"title": step["title"], "brief": brief, "is_check": step["is_check"]}])
        if bad:
            raise ToolError(f"Step {step['label']} is not ready for an executor: {bad[0]}. Split it into steps of 1–5 files "
                            "(tf_task action=plan) or complete the brief (do, files, done_when, check).")
        task_row = st._task(step["task_id"])
        if task_row["status"] in ("done",):
            raise ToolError(f"Step {step['label']} belongs to the already closed task #{task_row['id']} — check step_id (tf_next).")
        from . import db
        for live in _tickets(ctx, pid, step["id"]):
            if (live["status"] == "open" and live["agent_id"] and not ctx.hub.get(f"agent_done:{live['agent_id']}")
                    and db.now() - live["ts"] < 2 * 3600 and not a.get("force")):
                raise ToolError(f"Step {step['label']} is already being worked on by an agent (ticket {live['id']}, {round((db.now() - live['ts']) / 60)} min). "
                                "Do not launch a second one on the same files: take another step (tf_next group=true) or wait for its report. "
                                "If the agent is surely gone — tf_result ticket=… outcome=cancelled and request a new ticket.")
        task = st._task(step["task_id"])
        d = router.dispatch(pid, "executor", task["id"], step)
        if d.get("escalate"):
            return d
        st.set_step(step["id"], "doing")
        from . import observer
        observer.reset_own(ctx.hub, pid)          # the orchestrator handed work out: its own-work count starts afresh
        lines += [f"Task: {task['title']} — step {step['label']}: {step['title']}" + (" [RISK: money/data/permissions/server]" if step["risk"] else ""),
                  f"What to do: {brief['do']}", "Files (change only these and their tests): " + ", ".join(brief["files"]),
                  f"Done when: {brief['done_when']}"]
        if brief.get("check"):
            lines.append(f"Check: {brief['check']}")
        if brief.get("dont_touch"):
            lines.append("Do not touch: " + ", ".join(brief["dont_touch"]))
        pack = ctxpack.render(ctxpack.pack(root, brief["files"]))
        if pack:
            lines += ["", "Context (collected by script, no need to search again):", pack]
        prev = [t for t in _tickets(ctx, pid, step["id"]) if t["status"] in ("fail", "late_fail")]
        if prev:
            lines += ["", "Previous attempts failed:"] + [f"- {t['slot']}: {t['note'][:300]}" for t in prev[-2:]]
    else:
        d = router.dispatch(pid, role, a.get("task_id"), None)
        if a.get("task"):
            lines.append(a["task"])
        elif role == "researcher":
            raise ToolError("A researcher needs task: what to find, why, and in what form to return it.")
    prompt = f"TF-TICKET: {d['ticket']}\n" + "\n".join(lines)
    out = {"ticket": d["ticket"], "subagent_type": f"taskflow:{ROLE_AGENT[role]}", "model": d["model"],
           "reason": d["reason"], "prompt": prompt}
    if d.get("effort"):
        out["effort"] = d["effort"]
    out["launch"] = ("Call Agent with these fields right away. Launch independent steps as several Agent calls in one message. "
                     "The agent may go to the background — that is fine: end the turn with one line \"an agent is working…\", its report will wake you.")
    if role == "executor":
        out["review"] = {"now": "right after the step — an independent reviewer (tf_review → tf_dispatch role=reviewer)", "phase_end": "review at the end of the phase",
                         "none": "no separate review needed"}[d["review"]]
        out["accept"] = "Before tf_result pass: tf_check step_id=… (the check command must pass) or in note — \"check not possible: <reason>\"."
    return out


def _tickets(ctx: Ctx, pid: str, step_id: int) -> list[dict]:
    from . import db
    return db.rows(ctx.hub.con, "SELECT * FROM ticket WHERE project_id=? AND step_id=? ORDER BY ts", (pid, step_id))


@tool("tf_result", "After the agent answers: close the ticket. outcome=pass — the work is accepted (for an executor the step is marked done); "
                   "fail — not accepted (a logic error, not the network): a ticket for the next rung comes back at once. note — briefly what and why.",
      {"ticket": S(), "outcome": S("pass|fail|cancelled"), "note": S()}, ["ticket", "outcome"])
def tf_result(ctx: Ctx, a: dict) -> dict:
    router = routing.Router(ctx.hub)
    t = router.ticket(a["ticket"])
    if not t:
        raise ToolError(f"Ticket {a['ticket']} does not exist.")
    if (a["outcome"] == "pass" and t["role"] == "executor" and t["step_id"] and not _checked(ctx, t["project_id"], t["step_id"], t["ts"])
            and not _no_check_reason(a.get("note", ""))):
        raise ToolError("A step is not accepted without a check: first tf_check step_id=" + str(t["step_id"]) + " (the step's check command must "
                        "really pass), then tf_result pass. If a command cannot check it — tf_result pass with note \"check not possible: <reason>\".")
    router.close(a["ticket"], a["outcome"], a.get("note", ""))
    _touch(ctx, a)
    out: dict = {"ticket": a["ticket"], "outcome": a["outcome"]}
    if t["role"] != "executor" or not t["step_id"]:
        return out
    st = ctx.store(a)
    if a["outcome"] == "pass":
        out.update(st.set_step(t["step_id"], "done", a.get("note", "")))
        ctx.hub.event(t["project_id"], "progress", {"percent": out["percent"], "step": t["step_id"], "status": "done"})
        if not _checked(ctx, t["project_id"], t["step_id"], t["ts"]):
            ctx.hub.event(t["project_id"], "step.unchecked", {"step": t["step_id"]})
        if out.get("phase_done"):
            out["hint"] = "Phase closed: check it as a whole (tf_check), review the phase (tf_review → tf_dispatch role=reviewer → tf_result), only then tf_save kind=phase."
    elif a["outcome"] == "fail":
        st.set_step(t["step_id"], "failed", a.get("note", ""))
        nxt = tf_dispatch(ctx, {"role": "executor", "step_id": t["step_id"], "project": a.get("project")})
        out["next"] = nxt
    return out


# ---------- journal ----------
@tool("tf_log", "An entry in the task memory: kind=log (what was done), decision (a decision made without asking), addendum (the owner's addendum "
                "and what changed in the plan), lesson (a lesson for the system: what got in the way and how it was fixed).",
      {"text": S(), "kind": S("log|decision|addendum|lesson"), "task_id": I()}, ["text"])
def tf_log(ctx: Ctx, a: dict) -> dict:
    st = ctx.store(a)
    kind = a.get("kind", "log")
    if kind not in ("log", "decision", "addendum", "lesson"):
        raise ToolError("kind: log|decision|addendum|lesson")
    tid = a.get("task_id") or (st.current_task() or {}).get("id")
    if kind == "lesson":
        ctx.hub.add_lesson(a["text"], scope=ctx.pid(a))
    if tid:
        st.log(tid, a["text"], kind=kind)
    elif kind != "lesson":
        raise ToolError("No current task — give task_id.")
    return {"ok": True, "task_id": tid}


# ---------- inbox and questions ----------
@tool("tf_inbox", "The owner's addenda and questions to the owner. action: list (new addenda) | done (id — the addendum is taken into account) | "
                  "ask (a question to the owner WITHOUT stopping the work: text, options, model_can_decide=false if access/money/an action is needed) | "
                  "answers (fresh answers) | decide (id, text — the arbiter's decision on an unanswered question).",
      {"action": S("list|done|ask|answers|decide"), "id": I(), "text": S(), "options": _obj("array", items=S()),
       "model_can_decide": B(), "task_id": I()}, ["action"])
def tf_inbox(ctx: Ctx, a: dict) -> dict:
    pid, act = ctx.pid(a), a["action"]
    if act == "list":
        return {"items": [{"id": i["id"], "kind": i["kind"], "text": i["short"] or i["text"], "at": time.strftime("%H:%M", time.localtime(i["ts"]))}
                          for i in ctx.hub.pending_inbox(pid, mark=True)]}
    if act == "done":
        ctx.hub.close_inbox(int(a["id"]))
        return {"ok": True}
    if act == "ask":
        if not a.get("text"):
            raise ToolError("The question needs text.")
        qid = ctx.hub.ask(pid, a["text"], a.get("options"), a.get("task_id"), a.get("model_can_decide", True))
        name = (ctx.hub.project(pid) or {}).get("name", "")
        opts = a.get("options") or []
        notify.owner(ctx.hub, pid, "question", a["text"] + (f" (options: {' / '.join(map(str, opts[:4]))})" if opts else ""),
                     title=f"Question — {name}", dedupe_min=0)
        after = config.load()["questions"]["arbiter_after_min"]
        return {"question_id": qid, "hint": f"The work does not stop: take what does not depend on the answer. "
                f"The answer will arrive in tf_status. After {after} min without an answer a decidable question goes to the arbiter."}
    if act == "answers":
        return {"answers": [{"id": q["id"], "question": q["text"], "answer": q["answer"]} for q in ctx.hub.fresh_answers(pid, mark=True)]}
    if act == "decide":
        q = ctx.hub.answer(int(a["id"]), a.get("text", ""), by="arbiter")
        return {"ok": True, "question": q["text"], "hint": "Write the decision into .project/decisions.md and into the final report."}
    raise ToolError("action: list|done|ask|answers|decide")


# ---------- checks, save points, review ----------
@tool("tf_check", "Free checks by script: the test command with a short digest (only what failed and the gist), syntax/linter of the changed "
                  "files, boundaries (\"only the allowed files changed\"), whether new code has tests. Transient failures are retried by themselves.",
      {"cmd": S("the check command; empty — static checks only"), "since": S("the hash to look at changes from"),
       "allowed": _obj("array", items=S(), description="allowed files/folders"), "step_id": I("take allowed/check from the step"),
       "timeout": I("seconds")})
def tf_check(ctx: Ctx, a: dict) -> dict:
    root = ctx.root(a)
    allowed, forbidden, cmd = a.get("allowed") or [], [], a.get("cmd") or ""
    if a.get("step_id"):
        b = ctx.store(a).step(int(a["step_id"]))["brief"]
        allowed = allowed or b.get("files") or []
        forbidden = b.get("dont_touch") or []
        cmd = cmd or b.get("check") or ""
    out: dict = {}
    since = a.get("since") or gitx.head(root)
    if gitx.is_repo(root) and since:
        bd = checks.boundaries(root, since, allowed, forbidden)
        out["changed"] = bd["changed"][:40]
        if not bd["ok"]:
            out["outside_allowed"] = bd["outside"]
            if bd["forbidden"]:
                out["touched_forbidden"] = bd["forbidden"]
        syn = checks.syntax(root, bd["changed"])
        if not syn["ok"]:
            out["syntax"] = syn["problems"]
        tp = checks.tests_present(bd["changed"])
        if not tp["ok"]:
            out["no_tests_for_new_code"] = True
    if cmd:
        r = checks.run(cmd, root, timeout=int(a.get("timeout") or 900))
        out["tests"] = {"ok": r["ok"], "digest": r["digest"], "seconds": r["seconds"]}
        if r.get("timed_out"):
            out["tests"]["timed_out"] = "the command did not finish in the allotted time and was stopped — this is not the tool hanging"
        if r["transient"]:
            out["tests"]["transient"] = "looks like a transient failure (network/busy file) — this is not a failed step, retry later"
    out["ok"] = not any(k in out for k in ("outside_allowed", "touched_forbidden", "syntax")) and out.get("tests", {}).get("ok", True)
    if a.get("step_id"):
        from . import db
        ctx.hub.put(f"check:{ctx.pid(a)}:{int(a['step_id'])}", {"ts": db.now(), "ok": out["ok"], "ran": bool(cmd), "cmd": cmd[:200]})
        if not cmd:
            out["note"] = "The step has no check command — only static checks ran; that is not enough for acceptance."
    return out


@tool("tf_save", "A git save point by template (the task export is already included). kind=pre-task — before a medium/large task: "
                 "saves everything unsaved, remembers the rollback point in the task and asks the backup guard for a snapshot.",
      {"message": S("in plain words a person understands"), "kind": S("step|phase|pre-task|done|memory"), "task_id": I(),
       "include_big": B("also save heavy new files (they are skipped by default)")}, ["message"])
def tf_save(ctx: Ctx, a: dict) -> dict:
    root, st = ctx.root(a), ctx.store(a)
    kind = a.get("kind", "step")
    if kind == "phase":
        _review_gate(ctx, a, st)
    try:
        r = gitx.savepoint(root, a["message"], author_line="Co-Authored-By: Claude <noreply@anthropic.com>",
                           include_big=bool(a.get("include_big")))
    except RuntimeError as e:
        raise ToolError(f"Save point not made: {e}. This does not stop the work: go on, you will save at the next step; "
                        "if it happens again — look at git status for huge new folders.") from e
    out = {"hash": r["hash"] or r.get("head"), "saved_files": r["files"]}
    if r.get("skipped_big"):
        out["skipped_big"] = r["skipped_big"][:15]
        out["skipped_hint"] = ("Heavy new files were left out of the save point (they are data or build output, not code). They usually belong in .gitignore — "
                               "add them there. If they really are needed in history — repeat tf_save with include_big=true.")
    pid = ctx.pid(a)
    if kind == "pre-task":
        tid = a.get("task_id") or (st.current_task() or {}).get("id")
        if tid:
            st.set_task(tid, base_commit=gitx.head(root))
            # the rollback point has just been written into the task's files: save them too, so the tree stays clean
            # and the point is in git, not only in the working copy
            try:
                gitx.savepoint(root, "task memory: rollback point recorded", author_line="Co-Authored-By: Claude <noreply@anthropic.com>")
            except RuntimeError:
                pass
        g = guardian.snapshot(pid, "pre-task", a["message"])
        out["backup"] = "snapshot requested from the backup guard" if g["ok"] else g["reason"]
    if kind in ("phase", "done", "pre-task"):
        ctx.hub.event(pid, "savepoint", {"kind": kind, "hash": out["hash"], "message": a["message"][:120]})
    return out


def _review_gate(ctx: Ctx, a: dict, st) -> None:
    """A "phase done" save only after the phase's review was closed (a reviewer ticket closed after the last accepted executor)."""
    from . import db
    pid = ctx.pid(a)
    tid = a.get("task_id") or (st.current_task() or {}).get("id")
    last_ex = db.row(ctx.hub.con, "SELECT MAX(closed) t FROM ticket WHERE project_id=? AND task_id=? AND role='executor' AND status='pass'",
                     (pid, tid))["t"]
    if not last_ex:
        return                                   # the orchestrator did the phase itself: nothing for a reviewer of cheaper work
    rev = db.row(ctx.hub.con, "SELECT MAX(closed) t FROM ticket WHERE project_id=? AND role IN('reviewer','final_reviewer') "
                              "AND status IN('pass','fail') AND closed>=?", (pid, last_ex))["t"]
    if not rev:
        raise ToolError("A \"phase done\" save only after the phase review: tf_review → tf_dispatch role=reviewer → Agent → tf_result "
                        "(pass — no remarks, fail — defects, they become steps). An ordinary save point is tf_save kind=step.")


@tool("tf_review", "Material for the reviewer: which steps were accepted since the last review (by any model; risky ones are marked) and a compact diff. "
                   "Hand the result to the reviewer agent (tf_dispatch role=reviewer). Tie a defect found to its step: tf_route action=blame.",
      {"task_id": I(), "since": S("hash; by default — the point of the last review or the start of the task"), "max_chars": I()})
def tf_review(ctx: Ctx, a: dict) -> dict:
    from . import db
    root, st, pid = ctx.root(a), ctx.store(a), ctx.pid(a)
    tid = a.get("task_id") or (st.current_task() or {}).get("id")
    if not tid:
        raise ToolError("No current task.")
    task = st._task(tid)
    key = f"review:{pid}:{tid}"
    since = a.get("since") or ctx.hub.get(key) or task["base_commit"]
    if not since and gitx.is_repo(root) and gitx.head(root):
        since = gitx.EMPTY_TREE                      # the task began in a repository without commits: everything is new
    if not since:
        raise ToolError("Do not know which point to look from: pass since=<hash>.")
    since_ts = float(ctx.hub.get(key + ":ts") or 0)
    steps = []
    for t in db.rows(ctx.hub.con, "SELECT * FROM ticket WHERE project_id=? AND task_id=? AND role='executor' AND status='pass' "
                                  "AND COALESCE(closed, ts)>=? ORDER BY ts", (pid, tid, since_ts)):
        s = st.step(t["step_id"])
        steps.append({"step_id": s["id"], "n": s["label"], "title": s["title"], "model": t["slot"], "risk": bool(s["risk"]),
                      "files": s["brief"].get("files", [])})
    digest = gitx.diff_digest(root, since, int(a.get("max_chars") or 24000))
    ctx.hub.put(key, gitx.head(root))
    ctx.hub.put(key + ":ts", db.now())
    return {"since": since, "steps": steps, "diff": digest,
            "hint": "Review is needed whatever model wrote the code. The reviewer looks at risky steps (risk) first."}


# ---------- routing ----------
@tool("tf_route", "Models. The executor is picked by the project table \"class → model, effort, review\" (low, mid, high, risk). action: show (table, roles, "
                  "escalation ladder, statistics) | digest (summary) | set_class (cls=low|mid|high|risk, model, effort, review=phase_end|now — "
                  "edits the table of THIS project) | set_role (role, model, effort) | set_ladder (ladder — the ladder on failure) | profile (name) | "
                  "blame (step_id, note — a defect found later in an accepted step). Every change needs a reason (reason).",
      {"action": S("show|digest|set_class|set_role|set_ladder|profile|blame|analysed"), "role": S(), "model": S(), "effort": S(),
       "review": S("phase_end|now"), "ladder": _obj("array", items=_obj("object", properties={"model": S(), "effort": S()})), "name": S(),
       "cls": S("low|mid|high|risk"), "step_id": I(), "note": S(), "reason": S()}, ["action"])
def tf_route(ctx: Ctx, a: dict) -> dict:
    act = a["action"]
    router = routing.Router(ctx.hub)
    try:
        if act == "show":
            cfg = config.load()
            p = config.profile(cfg)
            pid = ctx.pid(a) if ctx.root(a, must=False) else None
            return {"profile": cfg["profile"], "profiles": list(cfg["profiles"]), "orchestrator": config.slot_key(p["orchestrator"]),
                    "roles": {r: config.slot_key(s) for r, s in p["roles"].items()},
                    "table": router.policy(pid), "ladder": [config.slot_key(s) for s in routing.ladder(cfg)],
                    "table_file": str(routing.project_table_file(ctx.root(a))) if pid else None}
        if act == "digest":
            return {"digest": router.digest(ctx.pid(a) if ctx.root(a, must=False) else None), "lessons": [x["text"] for x in ctx.hub.lessons(last=10)]}
        if act == "analysed":
            router.mark_analysed()
            return {"ok": True}
        if act == "blame":
            t = router.blame(ctx.pid(a), int(a["step_id"]), a.get("note", ""))
            return {"ok": bool(t), "model": t["slot"] if t else None}
        reason = a.get("reason") or ""
        if not reason:
            raise ToolError("A routing change needs a reason (reason).")
        if act == "set_class":
            routing.set_project_row(ctx.root(a), a.get("cls") or "", {"model": a.get("model"), "effort": a.get("effort"),
                                                                     "review": a.get("review")}, reason)
        elif act == "set_role":
            config.set_role(a["role"], a["model"], a.get("effort"))
        elif act == "set_ladder":
            config.set_ladder(a.get("ladder") or [])
        elif act == "profile":
            config.update({"profile": a["name"]})
        else:
            raise ToolError("action: show|digest|set_class|set_role|set_ladder|profile|blame (pin and min_rung are replaced by the table: set_class)")
    except (config.ConfigError, KeyError) as e:
        raise ToolError(str(e)) from e
    ctx.hub.event(None, "routing.changed", {"action": act, "reason": reason, "args": {k: v for k, v in a.items() if k not in ("action", "reason")}})
    ctx.hub.add_lesson(f"routing: {act} {({k: v for k, v in a.items() if k not in ('action', 'reason', 'project')})} — {reason}")
    return {"ok": True, "now": tf_route(ctx, {"action": "show"})}


# ---------- assorted ----------
@tool("tf_util", "Assorted. action: report (final/interim report from the data: task_id) | usage (usage in % of the weekly limit by task, role, model) | "
                 "context_pack (files — a map of files and links) | original (id — the original text of a long message) | "
                 "coverage (id, summary — a check that the summary lost nothing) | nemotron (text, system — draft work by a free model; "
                 "not for texts to the owner and not for secrets) | freshness (stale memory files) | backup (backup guard state) | backup_register (data, exclude) | "
                 "journal (the plugin's work log: who launched what, why a turn ended, what the protection refused; lines, grep, all=true — all projects) | "
                 "observer_reports (the observer's reports on the plugin's work — material for improving it; all=true — including reviewed ones; done=true — mark them reviewed).",
      {"action": S("report|usage|context_pack|original|coverage|nemotron|freshness|backup|backup_register|journal|observer_reports"), "task_id": I(), "id": I(),
       "files": _obj("array", items=S()), "summary": S("the summary JSON"), "text": S(), "system": S(),
       "lines": I("journal: how many last lines, 60 by default"), "grep": S("journal: show only lines with this text"),
       "all": B("journal: all projects; observer_reports: reviewed ones too"), "done": B("observer_reports: mark all as reviewed"),
       "data": _obj("array", items=S()), "exclude": _obj("array", items=S())}, ["action"])
def tf_util(ctx: Ctx, a: dict) -> dict:
    act = a["action"]
    if act == "journal":
        from . import journal
        name = ""
        if not a.get("all") and ctx.root(a, must=False):
            name = (ctx.hub.project(ctx.pid(a)) or {}).get("name", "")
        return {"folder": str(journal.log_dir()), "format": "date time | project | chat | event | what happened",
                "lines": journal.tail(int(a.get("lines") or 60), project=name, grep=a.get("grep") or "")}
    if act == "observer_reports":
        from . import observer
        if a.get("done"):
            return {"moved_to_done": observer.mark_done(), "folder": str(observer.reports_dir() / "done")}
        return {"folder": str(observer.reports_dir()), "agent": "on script flags" if observer.enabled() else "off",
                "reports": observer.reports(include_done=bool(a.get("all")))}
    root = ctx.root(a)
    if act == "report":
        from . import reports
        return reports.task_report(ctx, a.get("task_id"))
    if act == "usage":
        return Usage(ctx.hub).breakdown(ctx.pid(a))
    if act == "context_pack":
        return {"pack": ctxpack.render(ctxpack.pack(root, a.get("files") or []))}
    if act == "original":
        return {"text": intake.original(root, int(a["id"]))}
    if act == "coverage":
        return intake.check_coverage(root, int(a["id"]), a.get("summary") or "")
    if act == "nemotron":
        try:
            r = nemotron.ask(a.get("text") or "", a.get("system") or "")
        except nemotron.NemotronError as e:
            raise ToolError(str(e)) from e
        Usage(ctx.hub).record(ctx.pid(a), "nemotron", source="nemotron", role="nemotron",
                              t_in=int(r["usage"].get("prompt_tokens") or 0), t_out=int(r["usage"].get("completion_tokens") or 0))
        return {"text": r["text"], "model": r["model"]}
    if act == "freshness":
        return {"stale": checks.memory_freshness(root)}
    if act == "backup":
        return guardian.status(ctx.pid(a))
    if act == "backup_register":
        p = ctx.hub.project(ctx.pid(a))
        return guardian.register(p["id"], p["name"], p["path"], a.get("data"), a.get("exclude"))
    raise ToolError("action: report|usage|context_pack|original|coverage|nemotron|freshness|backup|backup_register|journal|observer_reports")


@tool("tf_project", "Projects. action: init (name, path?, about? — a new project: .project/, git, registration, first backup) | list | "
                    "finish (the project is done) | reopen | priority (value low|mid|high) | migrate (move a v4 project to 2.0).",
      {"action": S("init|list|finish|reopen|priority|migrate"), "name": S(), "path": S(), "about": S(), "value": S(), "id": S()}, ["action"])
def tf_project(ctx: Ctx, a: dict) -> dict:
    act = a["action"]
    if act == "list":
        return {"projects": [{"id": p["id"], "name": p["name"], "path": p["path"], "status": p["status"], "priority": p["priority"]}
                             for p in ctx.hub.projects()]}
    if act == "init":
        if not a.get("name"):
            raise ToolError("A project name (name) is needed.")
        root = Path(a.get("path") or ctx.cwd)
        info = migrate.init_project(root, a["name"], a.get("about", ""))
        p = ctx.hub.register_project(root, a["name"])
        save = gitx.savepoint(root, "project memory: created (task-flow 2.0)")
        g = guardian.register(p["id"], p["name"], p["path"])
        return {"project": p["id"], "root": info["root"], "created": info["created"], "savepoint": save["hash"],
                "backup": "registered with the backup guard" if g["ok"] else g["reason"]}
    pid = a.get("id") or ctx.pid(a)
    if act == "finish":
        return {"project": ctx.hub.set_project(pid, status="finished")}
    if act == "reopen":
        return {"project": ctx.hub.set_project(pid, status="active")}
    if act == "priority":
        try:
            return {"project": ctx.hub.set_project(pid, priority=a.get("value"))}
        except ValueError as e:
            raise ToolError(str(e)) from e
    if act == "migrate":
        return migrate.migrate(ctx.root(a))
    raise ToolError("action: init|list|finish|reopen|priority|migrate")


def call(ctx: Ctx, name: str, args: dict) -> dict:
    if name not in TOOLS:
        raise ToolError(f"There is no tool {name}.")
    try:
        return TOOLS[name]["fn"](ctx, args or {})
    except (StoreError, ValueError) as e:
        raise ToolError(str(e)) from e
