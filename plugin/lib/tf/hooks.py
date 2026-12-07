"""Hook entry point: python hooks.py <Event>. Reads the hook JSON on stdin, prints the hook answer.

Hooks do the mechanical part of task-flow so the model does not have to remember it:
load state at chat start and after compaction, deliver owner additions mid-work,
refuse destructive commands, hold agent calls to their tickets, count tokens.
A hook must never break the session: any error ends silently with exit code 0.
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tf import journal, paths, safety  # noqa: E402  (light: the security list never waits for the database)

config = guardian = intake = migrate = notify = routing = None
Hub = Store = Context = Usage = context_tokens = subagent_transcript = None


def _heavy() -> None:
    """Everything beyond the security list. A hook runs on every tool call, so the cheap
    answers (a harmless command, a folder that is no project) must not pay for these imports."""
    global config, guardian, intake, migrate, notify, routing, Hub, Store, Context, Usage, context_tokens, subagent_transcript
    if Hub is not None:
        return
    from tf import config as _config, guardian as _guardian, intake as _intake, migrate as _migrate
    from tf import notify as _notify, routing as _routing
    from tf.hub import Hub as _Hub
    from tf.store import Store as _Store
    from tf.usage import Context as _Context, Usage as _Usage, context_tokens as _ct, subagent_transcript as _st
    config, guardian, intake, migrate, notify, routing = _config, _guardian, _intake, _migrate, _notify, _routing
    Hub, Store, Context, Usage, context_tokens, subagent_transcript = _Hub, _Store, _Context, _Usage, _ct, _st


if __name__ != "__main__":
    _heavy()

MODES = {"development": "dev", "continue": "continue", "spec": "spec", "planning": "spec", "audit": "audit",
         "discussion": "talk", "addendum": "addendum", "force-addendum": "force"}
MODE_HINT = {
    "dev": "Mode \"Development\": a new task, a batch of tasks or a ready spec — run it by the task-flow skill from taking in the message.",
    "continue": "Mode \"Continue\": call tf_status and go on from where the work stopped, without new planning.",
    "spec": "Mode \"Spec/Planning\": work by the taskflow:tf-modes skill (section \"Spec\"). You lead the dialogue, the architect writes the final spec; do not touch code until the owner says go.",
    "audit": "Mode \"Audit\": work by the taskflow:tf-modes skill (section \"Audit\"): several cold auditors → a \"pros and cons\" summary → tasks into the queue.",
    "talk": "Mode \"Discussion\": just a discussion. No tasks, files or agents; reading the project memory is fine.",
    "force": "The owner's force-addendum: the owner interrupted the work on purpose. First work out what the owner wants to change, record it (tf_log kind=addendum), "
             "fix the plan; if the change is about something else — then go back to the interrupted step (tf_status shows where the work stopped).",
}


def _out(event: str, context: str = "", **extra) -> None:
    if not context and not extra:
        return
    body = {"hookEventName": event, **extra}
    if context:
        body["additionalContext"] = context
    sys.stdout.write(json.dumps({"hookSpecificOutput": body}, ensure_ascii=False))


def _decide(decision: str, reason: str) -> None:
    sys.stdout.write(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                                        "permissionDecisionReason": reason}}, ensure_ascii=False))


class Env:
    def __init__(self, data: dict):
        self.data = data
        self.sid = data.get("session_id") or ""
        self.root = paths.find_project_root(data.get("cwd") or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
        self.hub = Hub()
        self.pid = self.hub.register_project(self.root)["id"] if self.root else None
        if self.sid:
            self.hub.touch_session(self.sid, self.pid, data.get("transcript_path") or "")
        self.main = not data.get("agent_id")          # False inside a subagent
        self.pname = (self.hub.project(self.pid) or {}).get("name", "") if self.pid else ""

    def log(self, event: str, text: str = "") -> None:
        journal.write(event, text, self.pname, self.sid)


# ---------- what the orchestrator must know right now ----------
def state_block(env: Env, full: bool) -> str:
    st = Store(env.root)
    p = env.hub.project(env.pid)
    L = [f"[task-flow 2.1] Project \"{p['name']}\"" + (" (finished)" if p["status"] == "finished" else "") + "."]
    if full:
        L.append("Work by the taskflow:task-flow skill (load it if it is not in the context). If the list also has the old "
                 "task-flow:task-flow skill (v1) — do not call it: this one replaces it. The project rules .project/RULES.md are above any task. "
                 "Tasks, the queue and the journal — only through the tf_* tools; the files .project/tasks and QUEUE.md are generated by themselves.")
    cur = st.current_task()
    if cur:
        pr = st.progress(cur["id"])
        nxt = st.next_steps(cur["id"])["steps"]
        L.append(f"Current task #{cur['id']} \"{cur['title']}\": {pr['percent']}%"
                 + (f", phase {pr['phase']} of {pr['phases']}" if pr["phases"] else "")
                 + (f". Stopped at: {cur['stopped_at']}" if cur["stopped_at"] else "")
                 + (f". Next step: {nxt[0]['label']} {nxt[0]['title']} (step_id {nxt[0]['id']})" if nxt else ""))
        more = len(st.queue()) - 1
        if more > 0:
            L.append(f"More tasks in the queue: {more}.")
    elif full:
        L.append("The task queue is empty.")
    st.close()
    L += urgent(env)
    return "\n".join(L)


def urgent(env: Env) -> list[str]:
    """Things delivered at the nearest point: stop flag, owner additions (urgent ones first), answers, overdue questions."""
    from tf import db
    L: list[str] = []
    if env.hub.flag(env.pid, "stop") == "1":
        env.hub.set_flag(env.pid, "stop", "told")
        L.append("STOP from the owner: finish the current step, make a save point (tf_save), report briefly and stop. Do not start anything new.")
    items = env.hub.pending_inbox(env.pid, mark=True)
    for i in sorted(items, key=lambda x: x["kind"] != "force"):
        text = i["short"] or i["text"]
        if i["kind"] == "force":
            L.append(f"URGENT addendum from the owner #{i['id']}: {text}\nThis matters more than the current step: finish only the action that is already "
                     "running, put the current step aside and deal with this now — record tf_log kind=addendum, fix the plan or create a task first "
                     f"(tf_task action=update fields={{position:1}}), then tf_inbox action=done id={i['id']}. A complaint about the result is task #1.")
        else:
            L.append(f"Addendum from the owner #{i['id']} (take it into account at the nearest checkpoint; record tf_log kind=addendum, fix the plan, then "
                     f"tf_inbox action=done id={i['id']}): {text}")
    # delivered but never taken in (the turn broke, the chat changed): once more, after 10 minutes
    for i in db.rows(env.hub.con, "SELECT * FROM inbox WHERE project_id=? AND status='delivered' AND delivered<?", (env.pid, db.now() - 600)):
        if env.hub.get(f"redelivered:{i['id']}"):
            continue
        env.hub.put(f"redelivered:{i['id']}", db.now())
        L.append(f"Addendum from the owner #{i['id']} was delivered earlier but not taken into account (no tf_inbox done). Take it into account now: {i['short'] or i['text']}")
    for q in env.hub.fresh_answers(env.pid, mark=True):
        who = "The owner answered" if q["status"] == "answered" else "The arbiter decided"
        L.append(f"{who} on the question \"{q['text'][:160]}\": {q['answer']}")
    after = int(config.load()["questions"]["arbiter_after_min"])
    for q in env.hub.overdue_questions(env.pid, after):
        if env.hub.get(f"arbiter_told:{q['id']}"):
            continue
        env.hub.put(f"arbiter_told:{q['id']}", db.now())
        L.append(f"Question to the owner #{q['id']} \"{q['text'][:120]}\" unanswered for {q['age_min']} min. It can be decided without the owner: tf_dispatch "
                 f"role=arbiter (in task — the question, the options, what depends on it) → Agent → tf_inbox action=decide id={q['id']} text=… → go on.")
    return L


def context_note(env: Env) -> str:
    """Sample the context size. Past the mark the work goes on: the owner is only reminded."""
    tp = env.data.get("transcript_path")
    if not (tp and env.pid and env.sid and env.main):
        return ""
    tokens = context_tokens(tp)
    if not tokens:
        return ""
    st = Context(env.hub).sample(env.pid, env.sid, tokens)
    if not st.get("remind"):
        return ""
    env.log("context", f"{tokens // 1000}k tokens — past the mark of {st['limit'] // 1000}k: a reminder, the work goes on")
    if st["changed"] and not _mod_alive(env.hub):
        notify.owner(env.hub, env.pid, "context", f"The chat already has {tokens // 1000}k tokens. The work goes on; a new chat — when convenient.")
    return (f"Chat context is {tokens // 1000}k tokens — past the mark of {st['limit'] // 1000}k. This is NOT a reason to stop: "
            "do not stop, do not ask for a new chat and do not wait for an answer. Go on with the work as it was going. "
            f"In every report to the owner add one line: \"Chat context {tokens // 1000}k — when convenient, open a new chat and press 'Continue'\".")


def _mod_alive(hub: Hub) -> bool:
    from tf import db
    return (db.now() - float(hub.get("mod_seen", 0) or 0)) < 120


def ensure_dispatcher() -> None:
    if os.environ.get("TASKFLOW_NO_DISPATCHER"):
        return
    port = config.load()["dispatcher"]["port"]
    s = socket.socket()
    s.settimeout(0.15)
    try:
        s.connect(("127.0.0.1", port))
        return
    except OSError:
        pass
    finally:
        s.close()
    exe = sys.executable
    pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.Popen([pyw if os.path.exists(pyw) else exe, os.path.join(os.path.dirname(os.path.abspath(__file__)), "dispatcher.py")],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags, close_fds=True)
    except OSError:
        pass


# ---------- events ----------
def session_start(env: Env) -> None:
    ensure_dispatcher()
    if not env.root:
        return
    notes = []
    if migrate.needs_migration(env.root):
        r = migrate.migrate(env.root)
        if r.get("migrated"):
            notes.append(f"The project was moved from task-flow v4 to 2.0: tasks moved {r['tasks']}, the old files are kept in .project/tasks/v4-migrated/.")
    if guardian.installed() and not env.hub.get(f"guard_registered:{env.pid}"):
        p = env.hub.project(env.pid)
        if guardian.register(p["id"], p["name"], p["path"])["ok"]:
            env.hub.put(f"guard_registered:{env.pid}", True)
    src = env.data.get("source") or "startup"
    journal.prune()
    env.log("session-start", {"startup": "new chat", "resume": "chat reopened", "compact": "after context compaction",
                              "clear": "chat cleared"}.get(src, src))
    env.hub.event(env.pid, "session.start", {"session": env.sid, "source": src})
    block = state_block(env, full=True)
    if src == "compact":
        block += "\nThe context was just compacted: all the state above comes from the store — go on from it without asking the owner again."
    _out("SessionStart", "\n".join([block, *notes]))


NOT_OWNER_PREFIXES = ("<agent-message", "[Subagent hand-back]", "[Task-Flow Observer", "<task-notification",   # subagents
                      "<cross-session-message", "<scheduled-task", "<local-command-caveat", "<local-command-stdout")   # other chats, schedules


def not_from_owner(text: str) -> bool:
    """Texts the harness delivers as a prompt but the owner never typed."""
    head = text.lstrip()[:300]
    return head.startswith(NOT_OWNER_PREFIXES) or "[Subagent hand-back]" in head


def user_prompt(env: Env) -> None:
    text = env.data.get("prompt") or ""
    m = re.match(r"\s*\[mode:\s*([^\]]+)\]", text, re.I)
    mode = MODES.get(m.group(1).strip().lower()) if m else None
    if not env.root:
        if mode in ("dev", "continue", "spec", "audit"):
            journal.write("prompt", f"mode {mode}, folder without a project — told to create the project", "", env.sid)
            _out("UserPromptSubmit", "This folder has no Task-Flow memory yet (.project). Do not ask the owner whether to create it: "
                 "create the project right away — tf_project action=init name=<a name from the owner's words or the folder name> — and go on by the mode.")
        return
    if not_from_owner(text):
        # a subagent's report, a background task or a scheduled prompt: it must not lift the owner's "stop"
        # or be saved as the owner's message — but the chat is working again
        env.hub.touch_session(env.sid, env.pid, working=True)
        set_activity(env, "working", "orchestrator is handling the result of background work")
        env.log("wake", "not the owner: " + " ".join(text.split())[:90])
        L = urgent(env)
        for key in ("web",):                         # no owner at night: each wake gets its own couple of look-ups
            env.hub.put(f"{key}:{env.sid}", None)
        if re.search(r"(?:report follows:|^)\s*\[Task-Flow Observer\]", text[:2500]):
            L.append("This is the plugin observer's report: it is already saved and is not meant for you. Do nothing about it and do not retell it "
                     "to the owner — go on with your work from where you were.")
        note = context_note(env)
        if note:
            L.append(note)
        _out("UserPromptSubmit", "\n".join(L))
        return
    env.hub.touch_session(env.sid, env.pid, working=True, mode=mode or "")
    env.hub.put(f"owner_msg:{env.sid}", _now())
    for key in ("guard", "web", "edits", "guard_hour"):  # a new message from the owner starts the counts afresh
        env.hub.put(f"{key}:{env.sid}", None)
    env.hub.put(f"confirm_wait:{env.pid}", None)
    # an agent outside the tickets only when the owner asked for it in this very message (the Audit button or plain words)
    direct = mode == "audit" or bool(re.search(r"agent\w*\s+directly|directly\s+(run\s+)?(the\s+)?agent|run\s+(the\s+)?agent\s+directly", text, re.I))
    env.hub.put(f"direct:{env.sid}", direct or None)
    set_activity(env, "working", "orchestrator is working")
    if env.hub.flag(env.pid, "stop"):
        env.hub.clear_flag(env.pid, "stop")          # a new message from the owner means "go on"
    L: list[str] = []
    if mode in MODE_HINT:
        L.append(MODE_HINT[mode])
    body = text[m.end():] if m else text
    limit = config.load()["intake"]["summarize_over_chars"]
    if len(body) > limit and mode not in ("talk", "continue") and not body.lstrip().startswith("/"):
        info = intake.save_original(env.root, body)
        L.append(f"The owner's message is long ({info['chars']} characters, {info['sentences']} sentences). The original is saved (id {info['id']}). "
                 f"First a lossless summary: tf_dispatch role=summarizer with task \"file {info['file']}, id {info['id']}\", "
                 f"then tf_util action=coverage id={info['id']} summary=<summary JSON>; if anything is missed — a second pass. Work from the summary, go to the original when something is unclear.")
    env.log("prompt", f"owner, mode {mode or 'auto'}, {len(body)} chars: " + " ".join(body.split())[:70])
    L += urgent(env)
    note = context_note(env)
    if note:
        L.append(note)
    _out("UserPromptSubmit", "\n".join(L))


def _now() -> float:
    from tf import db
    return db.now()


def set_activity(env: Env, kind: str, text: str) -> None:
    """What the chat is doing right now, in the owner's words — the mod shows it."""
    if env.sid:
        env.hub.put(f"activity:{env.sid}", {"ts": _now(), "kind": kind, "text": text})


def pre_tool_static(data: dict) -> bool:
    """The security list. Needs no database, so nothing can make it skip. True when it answered."""
    tool, inp = data.get("tool_name") or "", data.get("tool_input") or {}
    if tool in ("Bash", "PowerShell"):
        hit = safety.check_command(inp.get("command") or "", data.get("cwd") or None)
        if hit:
            kind, why = hit
            if kind == "deny":
                _decide("deny", f"Refused by the history protection: {why}. History is not rewritten: only new save points, rollback via git revert.")
            elif data.get("agent_id"):
                # a subagent works in the background: a dialog there has no one to answer it and would hang the agent
                _decide("deny", f"Task-Flow: a dangerous action — {why}. Nobody will confirm it for a background agent. Do not run it and do not work around it with "
                                "another spelling: do the rest and write in the report that the orchestrator must run this action with the owner's confirmation.")
            else:
                confirm(data, f"a dangerous action — {why}", inp.get("command") or "")
            return True
    elif tool in ("Edit", "Write", "NotebookEdit", "MultiEdit"):
        hit = safety.check_file(inp.get("file_path") or inp.get("notebook_path") or "")
        if hit:
            if data.get("agent_id"):
                _decide("deny", f"Task-Flow: {hit[1]} — may be changed only with the owner's confirmation, and a background agent will not get it. "
                                "Do not change this file; write in the report what needs to change and why.")
            else:
                confirm(data, hit[1], inp.get("file_path") or inp.get("notebook_path") or "")
            return True
    return False


_YES = re.compile(r"\ballow|\bapprove|\byes\b|\bok\b|\bconfirm|\bgo\s+ahead", re.I)
_NO = re.compile(r"\bno\b|\bnot\s+allow|\bdon'?t\b|\bdeny|\bforbid|\bcancel", re.I)
OWNER_NEAR_MIN = 15


def confirm(data: dict, why: str, what: str) -> None:
    """A dangerous action in the main chat. The window of the app is the owner's to press — never ours.

    The owner wrote in the last minutes → the app's own confirmation window, and a notice that it waits.
    The owner is away → no window that would hang the chat for hours: the action is refused with a question to the
    owner (panel and toast); the orchestrator takes other work. Once the owner answers "Allow", the same command
    opens the window again."""
    sid = data.get("session_id") or ""
    try:
        _heavy()
        from tf import db
        root = paths.find_project_root(data.get("cwd") or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
        if not root:
            _decide("ask", f"Task-Flow: {why}. The owner's confirmation is needed.")
            return
        hub = Hub()
        pid = hub.register_project(root)["id"]
        key = f"confirm_q:{pid}:{zlib.crc32(' '.join(what.split()).encode('utf-8'))}"
        qid = hub.get(key)
        q = db.row(hub.con, "SELECT * FROM question WHERE id=?", (qid,)) if qid else None
        near = db.now() - float(hub.get(f"owner_msg:{sid}") or 0) < OWNER_NEAR_MIN * 60
        allowed = bool(q and q["status"] == "answered" and _YES.search(q["answer"] or "") and not _NO.search(q["answer"] or ""))
        if near or allowed:
            hub.put(f"confirm_wait:{pid}", {"ts": db.now(), "what": " ".join(what.split())[:160], "why": why, "session": sid})
            hub.event(pid, "confirm.wait", {"why": why, "what": " ".join(what.split())[:160]})
            notify.owner(hub, pid, "confirm", f"Waiting for confirmation in the app window: {why}")
            journal.write("confirm", f"confirmation window: {why}", (hub.project(pid) or {}).get("name", ""), sid)
            _decide("ask", f"Task-Flow: {why}. The owner's confirmation is needed.")
            return
        if not q or q["status"] != "open":
            qid = hub.ask(pid, f"Allow the action ({why})? Command: {' '.join(what.split())[:220]}", ["Allow", "No"], model_can_decide=False)
            hub.put(key, qid)
            notify.owner(hub, pid, "question", f"Your permission is needed: {why}", dedupe_min=0)
        journal.write("confirm", f"the owner is away: question #{qid} instead of a window — {why}", (hub.project(pid) or {}).get("name", ""), sid)
        _decide("deny", f"Task-Flow: {why} — the owner's confirmation is needed, but the owner is not at the screen now, and a confirmation window would stop "
                        f"the work for hours. This is WAITING FOR THE OWNER: question #{qid} was asked (the Questions panel and a notification). Do not work around it with "
                        "another spelling. Take other work now that does not depend on it (mark the task with this action waiting). "
                        "When the answer \"Allow\" arrives — repeat this same command: then the confirmation window will open.")
    except Exception as e:
        journal.write("ERROR", f"confirmation: {type(e).__name__}: {e}", "", sid)
        _decide("ask", f"Task-Flow: {why}. The owner's confirmation is needed.")


WEB_TOOLS = ("WebSearch", "WebFetch")


def pre_tool(env: Env) -> None:
    tool, inp = env.data.get("tool_name") or "", env.data.get("tool_input") or {}
    if tool in ("Agent", "Task"):
        prompt, sub = inp.get("prompt") or "", inp.get("subagent_type") or ""
        ticketed = bool(routing.TICKET_RE.search(prompt))
        problem = routing.Router(env.hub).verify_call(prompt, inp.get("model"), inp.get("effort"), sub)
        if not problem and "tf-" in sub and not ticketed:
            problem = "Task-flow agents are launched by ticket: first tf_dispatch (it picks the model and builds the assignment), then Agent with its prompt."
        if not problem and env.root and env.main and not ticketed and sub.split(":")[-1] in ("", "general-purpose", "claude") \
                and not env.hub.get(f"direct:{env.sid}"):
            problem = ("Task-Flow: in a project agents are launched by ticket — tf_dispatch role=… (executor, scout, researcher, critic, reviewer…) → "
                       "Agent with the issued subagent_type, model, effort and prompt. That way the project table picks the model and the work is counted. "
                       "An agent directly is allowed only if the owner asked for it in their message (the Audit button or the words \"run the agent directly\").")
        if not problem and env.main and env.root and env.hub.flag(env.pid, "stop") and "tf-observer" not in sub:
            problem = "The owner pressed Stop: do not launch new agents. Finish the current step, tf_save, report briefly and stop."
        if problem:
            env.log("deny", f"agent launch {sub}: {problem}")
            _decide("deny", problem)
        else:
            env.log("agent", f"launch {sub or 'agent'} model={inp.get('model') or '-'}: {(inp.get('description') or '')[:60]}")
    elif tool in WEB_TOOLS and env.root and env.main:
        # the orchestrator's context is the dearest one: a couple of look-ups are fine, a research is an agent's job
        allowed = int(config.load().get("web", {}).get("main_calls", 2))
        n = int(env.hub.get(f"web:{env.sid}") or 0) + 1
        env.hub.put(f"web:{env.sid}", n)
        if n > allowed:
            env.log("deny", f"{tool} #{n} in the main chat — sent to a researcher")
            _decide("deny", f"Task-Flow: this is web search #{n} in the main chat already. The orchestrator does not run a big search itself — it clogs "
                            "the context of the expensive model. Give it to a researcher: tf_dispatch role=researcher task=\"what to find, why and in what form "
                            "to return it\" → Agent with the issued subagent_type, model and prompt. It returns a digest with sources; several topics — several "
                            "researchers in one message.")


def agent_file(env: Env, agent_id: str) -> str:
    """The subagent's own transcript, if it can be found."""
    given = env.data.get("agent_transcript_path")
    if given and os.path.exists(given):
        return str(given)
    s = env.hub.session(env.sid) or {}
    f = subagent_transcript(s.get("transcript") or env.data.get("transcript_path") or "", agent_id)
    return str(f) if f else ""


def agent_ticket(env: Env, agent_id: str, prompt: str = "") -> dict | None:
    """The ticket a subagent was launched with (its task starts with TF-TICKET)."""
    if not agent_id:
        return None
    if not prompt:
        f = agent_file(env, agent_id)
        if f:
            try:
                with open(f, "r", encoding="utf-8", errors="replace") as h:
                    prompt = h.read(8000)
            except OSError:
                prompt = ""
    m = routing.TICKET_RE.search(prompt or "")
    return routing.Router(env.hub).ticket(m.group(1)) if m else None


def account_agent(env: Env, agent_id: str, prompt: str = "", response: dict | None = None) -> None:
    """Charge a finished subagent to its ticket — once, whichever hook sees it first."""
    if not agent_id or env.hub.get(f"agent_done:{agent_id}"):
        return
    t = agent_ticket(env, agent_id, prompt)
    if not t:
        return
    env.hub.put(f"agent_done:{agent_id}", True)
    Usage(env.hub).collect_agent(t, env.sid, agent_id, response)
    env.hub.event(t["project_id"], "agent.finished", {"ticket": t["id"], "agent": agent_id, "role": t["role"], "model": t["slot"]})


def post_tool(env: Env) -> None:
    if not env.root:
        return
    tool, inp = env.data.get("tool_name") or "", env.data.get("tool_input") or {}
    if tool in ("Agent", "Task"):
        resp = env.data.get("tool_response")
        resp = resp if isinstance(resp, dict) else {}
        agent_id = str(resp.get("agentId") or resp.get("agent_id") or "")
        m = routing.TICKET_RE.search(inp.get("prompt") or "")
        if m and agent_id:
            running = resp.get("status") in ("async_launched", "running") or bool(inp.get("run_in_background"))
            t = routing.Router(env.hub).ticket(m.group(1)) or {}
            env.hub.event(env.pid, "agent.started" if running else "agent.returned",
                          {"ticket": m.group(1), "agent": agent_id, "role": t.get("role"), "model": t.get("slot"), "step": t.get("step_id")})
            env.hub.con.execute("UPDATE ticket SET agent_id=? WHERE id=?", (agent_id, m.group(1)))
            if not running:
                account_agent(env, agent_id, inp.get("prompt") or "", resp)
            env.log("agent-bg" if running else "agent-back", f"ticket {m.group(1)}: " + ("the agent went to the background, its report will wake the orchestrator"
                                                                                       if running else "the agent returned an answer"))
    if not env.main:
        return                       # inside a subagent: deliveries and reminders are for the orchestrator only
    if tool in ("Bash", "PowerShell", "Edit", "Write", "MultiEdit", "NotebookEdit"):
        env.hub.put(f"confirm_wait:{env.pid}", None)          # a tool ran after it: any window there was is closed
        path = str(inp.get("file_path") or "").replace("\\", "/")
        if "/.project/" not in path:
            from tf import observer
            observer.count_own(env.hub, env.pid, "edit" if tool not in ("Bash", "PowerShell") else "cmd")
    L = urgent(env)
    if L:
        env.log("deliver", " / ".join(x[:80] for x in L))
    note = context_note(env) if tool in ("Agent", "Task", "Bash", "PowerShell") else ""
    if note:
        L.append(note)
    nudge = own_work_nudge(env, tool, inp)
    if nudge:
        L.append(nudge)
    look = observer_note(env)
    if look:
        L.append(look)
    _out("PostToolUse", "\n".join(L))


def observer_note(env: Env) -> str:
    """Layer 1 of the observer counts every few minutes; the agent is asked for only when it raised a flag."""
    try:
        from tf import observer
        if ((env.hub.session(env.sid) or {}).get("mode") or "") in QUIET_MODES:
            return ""
        return observer.request(env.hub, env.root, env.pid, env.pname, env.sid)     # layer 1 always; the agent only on a flag
    except Exception as e:
        env.log("ERROR", f"observer: {type(e).__name__}: {e}")
        return ""


def own_work_nudge(env: Env, tool: str, inp: dict) -> str:
    """The orchestrator editing file after file itself is the costly way: remind it to hand steps to executors."""
    if tool not in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        return ""
    path = str(inp.get("file_path") or inp.get("notebook_path") or "").replace("\\", "/")
    if "/.project/" in path or path.startswith(".project/"):
        return ""
    n = int(env.hub.get(f"edits:{env.sid}") or 0) + 1
    env.hub.put(f"edits:{env.sid}", n)
    if n != 4 and n % 12:
        return ""
    st = Store(env.root)
    try:
        cur = st.current_task()
    finally:
        st.close()
    if not cur:
        return ""
    env.log("nudge", f"the orchestrator edits files itself ({n}) — reminded to hand steps to executors")
    return (f"Task-Flow: you have edited files yourself {n} times in this assignment. You are the orchestrator: hand plan steps to executors "
            "(tf_next group=true → tf_dispatch role=executor step_id=… → Agent), independent steps — several agents in one message. "
            "Do only few-line edits yourself.")


def subagent_stop(env: Env) -> None:
    if not env.root:
        return
    aid = str(env.data.get("agent_id") or "")
    t = agent_ticket(env, aid)
    account_agent(env, aid)
    env.log("agent-done", f"agent {env.data.get('agent_type') or (t or {}).get('role') or ''} finished")
    if t and t["role"] == "observer":
        from tf import observer
        text = str(env.data.get("last_assistant_message") or "") or observer.last_text(agent_file(env, aid))
        observer.save_report(env.hub, t, text)


DONE_STATUS = ("completed", "complete", "done", "failed", "killed", "stopped", "cancelled", "canceled", "error", "finished")
WORK_MODES = ("dev", "continue", "addendum", "force", "audit")
QUIET_MODES = ("talk", "spec")


BG_TRUST_MIN = {"subagent": 120, "workflow": 120, "teammate": 120}   # others (a dev server, a watcher, a monitor): 30 minutes


def background_work(env: Env) -> list[str]:
    """What still runs behind the chat and will wake the orchestrator by itself.

    Only for a while: a dev server or a watcher never ends, and an agent may hang — past its time a task
    no longer counts as "it will wake me", or the chat would sleep till morning with work left."""
    tasks = env.data.get("background_tasks")
    out: list[str] = []
    if isinstance(tasks, list):
        now = _now()
        seen = env.hub.get(f"bg_seen:{env.sid}")
        seen = seen if isinstance(seen, dict) else {}
        fresh: dict = {}
        for t in tasks:
            if not isinstance(t, dict):
                continue
            desc = str(t.get("description") or "").lower()
            if "tf-observer" in str(t.get("agent_type") or "") or "plugin observer" in desc or "plugin watcher" in desc:
                continue                      # the observer only watches: it is not work that will move the task on
            if str(t.get("status") or "running").lower() in DONE_STATUS:
                continue
            tid = str(t.get("id") or desc or t.get("command") or "")
            first = float(seen.get(tid) or now)
            fresh[tid] = first
            if now - first > 60 * BG_TRUST_MIN.get(str(t.get("type")), 30):
                continue
            kind = {"subagent": "agent", "shell": "command", "monitor": "monitor", "workflow": "process"}.get(str(t.get("type")), "task")
            out.append(f"{kind}: {str(t.get('description') or t.get('agent_type') or t.get('command') or '').strip()[:60]}")
        env.hub.put(f"bg_seen:{env.sid}", fresh)
        return out
    # an older app that does not say: trust our own tickets (an agent launched lately and not yet returned)
    from tf import db
    for t in db.rows(env.hub.con, "SELECT role, slot FROM ticket WHERE project_id=? AND status='open' AND agent_id!='' AND role!='observer' AND ts>?",
                     (env.pid, db.now() - 2 * 3600)):
        out.append(f"agent: {t['role']} ({t['slot']})")
    return out


HOLD_TIMES = 3


def _hold(hub, sid: str, sig: str) -> int:
    """How many times the turn was already sent back with nothing changed since (0 = first). HOLD_TIMES = give up."""
    g = hub.get(f"guard:{sid}")
    n = int(g.get("n") or 0) if isinstance(g, dict) and g.get("sig") == sig else 0
    if n < HOLD_TIMES:
        hub.put(f"guard:{sid}", {"sig": sig, "n": n + 1})
    return n


def stop_guard(env: Env) -> tuple[str, str, str]:
    """Why the turn may end — or why it may not. Returns (kind, text for the owner, order to the orchestrator).

    The owner's complaint this answers: the orchestrator ended its turn with work left and nothing running.
    A turn may end when the owner stopped it, when something runs in the background and will wake it,
    when nothing is left, when everything left waits for the owner, or in a talk. Otherwise it is sent back
    to work — once per piece of progress, so a stuck orchestrator cannot spin for ever.
    """
    from tf import db
    hub, pid, sid = env.hub, env.pid, env.sid
    from tf import observer
    if hub.flag(pid, "stop"):
        return "owner_stop", "stopped with the Stop button", ""
    lw = observer.limit_wait(hub)
    if lw:
        return "limit", f"waiting for the 5-hour limit reset ({lw.get('percent')}%)" + (f" until {lw['until']}" if lw.get("until") else ""), ""
    stale = db.rows(hub.con, "SELECT id, short, text FROM inbox WHERE project_id=? AND status='delivered' ORDER BY id", (pid,))
    if stale and _hold(hub, sid, "inbox:" + ",".join(str(i["id"]) for i in stale)) < 1:
        i = stale[0]
        return "blocked", f"addendum #{i['id']} not taken into account — sent back", (
            f"Task-Flow: the owner's addendum #{i['id']} was delivered but not taken into account: \"{(i['short'] or i['text'])[:300]}\". "
            f"Take it into account now: tf_log kind=addendum, fix the plan or create a task, then tf_inbox action=done id={i['id']}. "
            + (f"Also not taken into account: {', '.join('#' + str(x['id']) for x in stale[1:6])}. " if len(stale) > 1 else "") + "Then go on with the work.")
    bg = background_work(env)
    if bg:
        return "background", "working in background — " + "; ".join(bg[:4]) + (f" and {len(bg) - 4} more" if len(bg) > 4 else ""), ""
    st = Store(env.root)
    try:
        queue = st.queue()
        work = [t for t in queue if t["status"] != "waiting"]
        waiting = [t for t in queue if t["status"] == "waiting"]
        prog = st.progress()
        nxt = ""
        if work:
            steps = st.next_steps(work[0]["id"])["steps"]
            nxt = f"{steps[0]['label']} {steps[0]['title']}" if steps else "no steps left — close the task (skill taskflow:tf-finish)"
    finally:
        st.close()
    questions = hub.questions(pid)
    if not work:
        after = int(config.load()["questions"]["arbiter_after_min"])
        late = [q for q in questions if q.get("model_can_decide") and q.get("age_min", 0) >= after]
        if late and waiting and _hold(hub, sid, "q:" + ",".join(str(q["id"]) for q in late)) < 1:
            q = late[0]
            order = (f"Task-Flow: question to the owner #{q['id']} \"{q['text'][:120]}\" has waited for an answer more than {after} minutes, and the work stands still. "
                     "In this case the owner allowed deciding without them: tf_dispatch role=arbiter (in task — the question, the options and what depends on it) → "
                     f"Agent → record its decision with tf_inbox action=decide id={q['id']} text=… → put the task back to work "
                     "(tf_task action=update fields={status:\"queue\"}) and go on. The arbiter does not decide on access, money or dangerous actions — leave those waiting.")
            return "blocked", "a question unanswered for over half an hour — handing it to the arbiter", order
        if waiting or questions:
            return "owner", "waiting for you: " + (questions[0]["text"][:90] if questions else (waiting[0]["wait_reason"] or waiting[0]["title"])[:90]), ""
        return "done", "queue is empty — all done", ""
    mode = (hub.session(sid) or {}).get("mode") or ""
    if mode in QUIET_MODES:
        return "talk", "discussion (a mode without work on tasks)", ""
    since = float(hub.get(f"owner_msg:{sid}", 0) or 0)
    touched = float(hub.get(f"work_touch:{pid}", 0) or 0) > since or bool(db.row(
        hub.con, "SELECT 1 x FROM ticket WHERE project_id=? AND role='executor' AND ts>? LIMIT 1", (pid, since)))
    if mode not in WORK_MODES and not touched:
        return "idle", "answered the message; did not take up tasks from the queue in this message", ""
    # progress = steps closed, plan changed, a working agent issued; a note in the journal is not progress
    tickets = db.row(hub.con, "SELECT COUNT(*) c FROM ticket WHERE project_id=? AND role NOT IN ('observer')", (pid,))["c"]
    sig = f"{prog['done']}/{prog['total']}/{len(queue)}/{tickets}"
    task = work[0]
    left = f"task #{task['id']} \"{task['title'][:70]}\" — {task['percent']}%, next: {nxt[:110]}"
    n = _hold(hub, sid, sig)
    hour = hub.get(f"guard_hour:{sid}") or []
    hour = [t for t in hour if db.now() - float(t) < 3600]
    if n < HOLD_TIMES and len(hour) >= 8:             # even with "progress", no more than 8 returns an hour without the owner
        n = HOLD_TIMES
    if n >= HOLD_TIMES:
        return "stalled", "stopped although work is left (" + left + ")", ""
    again = "" if not n else (f"This is reminder #{n + 1} in a row, and nothing has moved since the last one: an answer in text without actions does not count. "
                              "Call tf_next as your very first action. If the next step cannot be done — say so with a tool: "
                              "a question via tf_inbox action=ask and status waiting, or tf_step status=failed with the reason, and take another step. ")
    order = ("Task-Flow: the turn is over, but the work is not. " + again + left + (f"; tasks in the queue in all: {len(work)}" if len(work) > 1 else "") + ". "
             "The owner said not to stop while there is something to do. Go on right now, without questions and without a report: "
             "tf_next group=true → tf_dispatch → Agent (independent steps — several agents in one message) → tf_result. "
             "A turn may end only like this: (1) everything is done; (2) the owner is needed — ask a question via tf_inbox action=ask, mark this task "
             "tf_task action=update fields={status:\"waiting\", wait_reason:…} and take the next one; (3) background work is running (an agent, a command) "
             "that will wake you by itself. A \"Remaining…\" list at the end of the turn is not a reason to stop.")
    hub.put(f"guard_hour:{sid}", hour + [db.now()])
    return "blocked", "wanted to stop with work left undone — sent back to work (" + left + ")", order


def _account(env: Env) -> None:
    try:
        st = Store(env.root)
        try:
            cur = st.current_task()
        finally:
            st.close()
        Usage(env.hub).collect_session(env.sid, cur["id"] if cur else None)
    except Exception as e:
        env.log("ERROR", f"usage accounting: {type(e).__name__}: {e}")


def turn_end(env: Env, event: str) -> None:
    if not env.root or not env.sid:
        return
    if event == "PreCompact":
        _account(env)
        env.log("compact", "the chat is being compacted; the state will come back from the store")
        return
    if event == "SessionEnd":
        env.hub.touch_session(env.sid, env.pid, working=False)
        set_activity(env, "closed", "chat closed")
        env.log("session-end", str(env.data.get("reason") or ""))
        _account(env)
        return
    if not env.main:
        _account(env)
        return
    try:
        kind, text, order = stop_guard(env)
    except Exception as e:
        kind, text, order = "error", f"the stop guard could not check the queue ({type(e).__name__}: {e})", ""
        env.log("ERROR", text)
    if order:                                   # the answer goes out first: nothing after it may lose it
        sys.stdout.write(json.dumps({"decision": "block", "reason": order}, ensure_ascii=False))
        sys.stdout.flush()
    try:
        env.hub.touch_session(env.sid, env.pid, working=kind in ("background", "blocked"))
        set_activity(env, kind, text)
        env.hub.event(env.pid, "turn.end", {"session": env.sid, "kind": kind, "text": text[:200]})
        last = " ".join(str(env.data.get("last_assistant_message") or "").split())[-110:]
        env.log("turn-end", f"{kind}: {text}" + (f" | end of answer: …{last}" if last else ""))
        if kind == "stalled":
            env.hub.event(env.pid, "stalled", {"session": env.sid, "text": text[:200]})
    except Exception as e:
        env.log("ERROR", f"turn end: {type(e).__name__}: {e}")
    _account(env)
    try:
        context_note(env)
        if kind == "stalled":
            notify.owner(env.hub, env.pid, "stalled", "The orchestrator stopped although work is left. The watchman will try to wake it; or press Continue.")
        elif kind == "done" and env.hub.get(f"last_end:{env.pid}") != "done":
            notify.owner(env.hub, env.pid, "queue.done", "The project has gone through the whole task queue.")
        env.hub.put(f"last_end:{env.pid}", kind)
        from tf import observer
        observer.scan(env.hub, env.root, env.pid, env.pname)
    except Exception:
        pass


HANDLERS = {"SessionStart": session_start, "UserPromptSubmit": user_prompt, "PreToolUse": pre_tool, "PostToolUse": post_tool,
            "SubagentStop": subagent_stop, "Stop": lambda e: turn_end(e, "Stop"), "SessionEnd": lambda e: turn_end(e, "SessionEnd"),
            "PreCompact": lambda e: turn_end(e, "PreCompact")}


def main() -> None:
    event = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        for stream in (sys.stdin, sys.stdout):
            stream.reconfigure(encoding="utf-8")
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else {}
        event = event or data.get("hook_event_name") or ""
        if event == "PreToolUse":
            if pre_tool_static(data):
                journal.write("guard", f"{data.get('tool_name')}: protection answered (refusal or the owner's confirmation): "
                              + str((data.get("tool_input") or {}).get("command") or (data.get("tool_input") or {}).get("file_path") or "")[:120],
                              "", data.get("session_id") or "")
                sys.exit(0)
            if data.get("tool_name") not in ("Agent", "Task", "WebSearch", "WebFetch"):
                sys.exit(0)
        if event == "PostToolUse" and data.get("agent_id") and data.get("tool_name") not in ("Agent", "Task"):
            sys.exit(0)             # inside a subagent nothing is delivered or counted per tool call
        if event in ("PostToolUse", "SubagentStop") and not paths.find_project_root(
                data.get("cwd") or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()):
            sys.exit(0)             # not a task-flow project: nothing to deliver or count
        _heavy()
        if event in HANDLERS:
            HANDLERS[event](Env(data))
    except SystemExit:
        raise
    except Exception as e:  # never break the session because of a hook
        import traceback
        where = traceback.extract_tb(e.__traceback__)[-1]
        journal.write("ERROR", f"{event}: {type(e).__name__}: {e} ({os.path.basename(where.filename)}:{where.lineno})",
                      "", (data.get("session_id") if isinstance(locals().get("data"), dict) else "") or "")
    sys.exit(0)


if __name__ == "__main__":
    main()
