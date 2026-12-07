"""The owner's complaints of 06.12.2026 as tests: the orchestrator must not drop the work, the context never
stops it, a web research goes to an agent, everything leaves a line in the journal, and a cold observer
looks at the plugin's work now and then."""
import json
import subprocess
import time

from conftest import PLAN, run_hook

from tf import config, db, gitx, intake, journal, observer, routing, tools  # noqa: F401
from tf.hub import Hub
from tf.store import Store


def ctx_text(out: dict) -> str:
    return out.get("hookSpecificOutput", {}).get("additionalContext", "")


def start(project, prompt="[mode: development] make online booking", plan=True):
    if plan:
        st = Store(project)
        st.create_task("Online booking", "complex", phases=PLAN)
        st.close()
    base = {"session_id": "s1", "cwd": str(project)}
    run_hook("SessionStart", base)
    run_hook("UserPromptSubmit", {**base, "prompt": prompt})
    return base


def kind(sid="s1"):
    return (Hub().get(f"activity:{sid}") or {}).get("kind")


# ---------- the stop guard ----------
def test_turn_cannot_end_while_work_is_left_and_nothing_runs(project):
    base = start(project)
    out = run_hook("Stop", {**base, "background_tasks": [], "last_assistant_message": "Remaining: steps 1.2–2.2"})
    assert out["decision"] == "block" and "tf_next" in out["reason"] and "Online booking" in out["reason"]
    assert kind() == "blocked" and Hub().session("s1")["working"] == 1
    # nothing moved: it is pushed harder, three times in all — only then it is let go and the owner is told honestly
    second = run_hook("Stop", {**base, "background_tasks": []})
    assert second["decision"] == "block" and "reminder #2" in second["reason"]
    assert run_hook("Stop", {**base, "background_tasks": []})["decision"] == "block"
    assert run_hook("Stop", {**base, "background_tasks": []}) == {}
    assert kind() == "stalled" and Hub().session("s1")["working"] == 0
    # a piece of progress — and the guard holds again
    st = Store(project)
    st.set_step(st.next_steps()["steps"][0]["id"], "done")
    st.close()
    assert run_hook("Stop", {**base, "background_tasks": []})["decision"] == "block"


def test_turn_may_end_when_agents_work_in_the_background(project):
    base = start(project)
    bg = [{"id": "a1", "type": "subagent", "status": "running", "description": "executor: module a"}]
    assert run_hook("Stop", {**base, "background_tasks": bg}) == {}
    assert kind() == "background" and "module a" in Hub().get("activity:s1")["text"] and Hub().session("s1")["working"] == 1
    # a finished agent is not work in progress, and the observer does not move the task on
    idle = [{"id": "a1", "type": "subagent", "status": "completed", "description": "executor"},
            {"id": "a2", "type": "subagent", "status": "running", "description": "Plugin observer", "agent_type": "taskflow:tf-observer"}]
    assert run_hook("Stop", {**base, "background_tasks": idle})["decision"] == "block"


def test_turn_may_end_for_the_honest_reasons(project):
    base = start(project)
    hub = Hub()
    pid = hub.projects()[0]["id"]
    hub.set_flag(pid, "stop", "1")                                          # the owner pressed Stop
    assert run_hook("Stop", {**base, "background_tasks": []}) == {} and kind() == "owner_stop"
    hub.clear_flag(pid, "stop")
    assert run_hook("Stop", {**base, "background_tasks": [], "agent_id": "sub1"}) == {}     # a subagent's own stop is not ours
    st = Store(project)
    st.set_task(st.current_task()["id"], status="waiting", wait_reason="need the payment gateway key")
    st.close()
    assert run_hook("Stop", {**base, "background_tasks": []}) == {} and kind() == "owner"   # everything left waits for the owner
    assert "key" in Hub().get("activity:s1")["text"]


def test_a_talk_or_a_plain_question_is_not_dragged_into_work(project):
    base = start(project, prompt="[mode: discussion] how is it best to store the bookings?")
    assert run_hook("Stop", {**base, "background_tasks": []}) == {} and kind() == "talk"
    run_hook("UserPromptSubmit", {**base, "prompt": "and how long will it take?"})                # no button, nothing touched
    assert run_hook("Stop", {**base, "background_tasks": []}) == {} and kind() == "idle"
    run_hook("UserPromptSubmit", {**base, "prompt": "well, go on then"})                   # no button, but it took the work up…
    tools.call(tools.Ctx(str(project)), "tf_next", {})
    assert run_hook("Stop", {**base, "background_tasks": []})["decision"] == "block"         # …so it may not drop it
    st = Store(project)                                                                       # nothing left — nothing to hold
    for s in [x for ph in st.task_view(st.current_task()["id"])["phases"] for x in ph["steps"]]:
        st.set_step(s["id"], "done")
    st.finish_task(st.current_task()["id"])
    st.close()
    assert run_hook("Stop", {**base, "background_tasks": []}) == {} and kind() == "done"


# ---------- the context never stops the work ----------
def test_big_context_only_reminds(project, tmp_path):
    base = start(project)
    tr = tmp_path / "chat.jsonl"
    row = {"type": "assistant", "message": {"model": "claude-opus-4", "usage": {"input_tokens": 1000, "cache_read_input_tokens": 640000,
                                                                              "cache_creation_input_tokens": 0, "output_tokens": 10}}}
    tr.write_text(json.dumps(row) + "\n", encoding="utf-8")
    out = ctx_text(run_hook("PostToolUse", {**base, "transcript_path": str(tr), "tool_name": "Bash", "tool_input": {"command": "dir"}}))
    assert "641k" in out and "NOT a reason to stop" in out and "do not ask for a new chat" in out
    assert ctx_text(run_hook("PostToolUse", {**base, "transcript_path": str(tr), "tool_name": "Bash", "tool_input": {"command": "dir"}})) == ""
    row["message"]["usage"]["cache_read_input_tokens"] = 230000                                # what used to "fill" the chat
    tr.write_text(json.dumps(row) + "\n", encoding="utf-8")
    run_hook("UserPromptSubmit", {**base, "prompt": "[mode: continue]", "session_id": "s2", "transcript_path": str(tr)})
    assert ctx_text(run_hook("PostToolUse", {**base, "session_id": "s2", "transcript_path": str(tr), "tool_name": "Bash",
                                             "tool_input": {"command": "dir"}})) == ""


# ---------- web research belongs to an agent ----------
def test_orchestrator_may_look_up_twice_then_must_send_a_researcher(project):
    base = start(project)
    web = {**base, "tool_name": "WebSearch", "tool_input": {"query": "telegram bot api limits"}}
    assert run_hook("PreToolUse", web) == {} and run_hook("PreToolUse", {**web, "tool_name": "WebFetch"}) == {}
    d = run_hook("PreToolUse", web)["hookSpecificOutput"]
    assert d["permissionDecision"] == "deny" and "role=researcher" in d["permissionDecisionReason"]
    assert run_hook("PreToolUse", {**web, "agent_id": "sub1"}) == {}                          # an agent searches as much as it needs
    run_hook("UserPromptSubmit", {**base, "prompt": "one more question"})                             # a new message — a new allowance
    assert run_hook("PreToolUse", web) == {}
    ctx = tools.Ctx(str(project))
    r = tools.call(ctx, "tf_dispatch", {"role": "researcher", "task": "find the Telegram Bot API limits, return a table"})
    assert r["subagent_type"] == "taskflow:tf-researcher" and r["model"] == "sonnet" and "Telegram Bot API limits" in r["prompt"]
    try:
        tools.call(ctx, "tf_dispatch", {"role": "researcher"})
        assert False, "a researcher without a task"
    except tools.ToolError as e:
        assert "task" in str(e)


# ---------- small things that made it stop or stumble ----------
def test_orchestrator_editing_file_after_file_is_reminded_to_delegate(project):
    base = start(project)
    edit = {**base, "tool_name": "Edit", "tool_input": {"file_path": str(project / "src" / "a.py")}}
    outs = [ctx_text(run_hook("PostToolUse", edit)) for _ in range(4)]
    assert outs[:3] == ["", "", ""] and "executors" in outs[3]
    memory = {**base, "tool_name": "Write", "tool_input": {"file_path": str(project / ".project" / "PASSPORT.md")}}
    assert ctx_text(run_hook("PostToolUse", memory)) == ""                                     # memory files are its own job


def test_folder_without_memory_is_set_up_without_asking(tmp_path):
    empty = tmp_path / "newproj"
    empty.mkdir()
    out = ctx_text(run_hook("UserPromptSubmit", {"session_id": "s9", "cwd": str(empty), "prompt": "[mode: development] make a bot"}))
    assert "tf_project action=init" in out and "Do not ask" in out
    assert run_hook("UserPromptSubmit", {"session_id": "s9", "cwd": str(empty), "prompt": "hello"}) == {}


def test_coverage_takes_a_plain_list_of_requirements(project):
    info = intake.save_original(project, "Make client booking. Add reminders. And a report at the end of the day.")
    r = intake.check_coverage(project, info["id"], json.dumps({"requirements": ["client booking", "reminders"]}, ensure_ascii=False))
    assert r["ok"] is False and r["without_source"] == [1, 2] and "src" in r["format"]
    assert intake.check_coverage(project, info["id"], '["booking"]')["ok"] is False
    good = {"requirements": [{"n": 1, "text": "booking", "src": [1]}, {"n": 2, "text": "reminders and a report", "src": [2, 3]}]}
    assert intake.check_coverage(project, info["id"], json.dumps(good, ensure_ascii=False))["ok"]


def test_save_point_leaves_out_heavy_new_files(project, monkeypatch):
    monkeypatch.setattr(gitx, "BIG_FILE", 2000)
    (project / "a.py").write_text("x = 1\n", encoding="utf-8")
    (project / "dump.bin").write_bytes(b"0" * 5000)
    r = tools.call(tools.Ctx(str(project)), "tf_save", {"message": "step: module a"})
    assert r["skipped_big"][0]["path"] == "dump.bin" and ".gitignore" in r["skipped_hint"]
    status = subprocess.run(["git", "-C", str(project), "status", "--porcelain"], capture_output=True, text=True).stdout
    assert "?? dump.bin" in status and "a.py" not in status
    r = tools.call(tools.Ctx(str(project)), "tf_save", {"message": "with data", "include_big": True})
    assert r["saved_files"] == 1 and "skipped_big" not in r
    # a pile of middling files: the heaviest folder is left out, the code goes in
    monkeypatch.setattr(gitx, "BIG_TOTAL", 3000)
    (project / "data").mkdir()
    for i in range(4):
        (project / "data" / f"{i}.csv").write_bytes(b"1" * 1500)
    (project / "b.py").write_text("y = 2\n", encoding="utf-8")
    r = gitx.savepoint(project, "step: module b")
    assert [x["path"] for x in r["skipped_big"]] == ["data/*"] and r["files"] == 1


def test_task_update_explains_what_can_be_changed(project):
    ctx = tools.Ctx(str(project))
    tools.call(ctx, "tf_task", {"action": "create", "title": "Task", "phases": PLAN})
    try:
        tools.call(ctx, "tf_task", {"action": "update", "fields": {"priority": "high"}})
        assert False
    except tools.ToolError as e:
        assert "position" in str(e)


# ---------- the journal ----------
def test_everything_leaves_a_line_in_the_journal(project, tf_home):
    base = start(project)
    run_hook("PreToolUse", {**base, "tool_name": "Bash", "tool_input": {"command": "git reset --hard"}})
    run_hook("Stop", {**base, "background_tasks": [], "last_assistant_message": "Remaining: steps 1.2–2.2. Continue?"})
    text = "\n".join(p.read_text(encoding="utf-8") for p in (tf_home / "logs").glob("*.log"))
    for want in ("session-start", "prompt | owner, mode dev", "guard | Bash: protection answered", "turn-end | blocked", "Continue?"):
        assert want in text, want
    assert "Test project | s1 |" in text
    r = tools.call(tools.Ctx(str(project)), "tf_util", {"action": "journal", "grep": "turn-end"})
    assert len(r["lines"]) == 1 and "blocked" in r["lines"][0] and r["folder"].endswith("logs")
    assert journal.tail(50, since=time.time() + 60) == [] and len(journal.tail(50, since=time.time() - 60)) >= 4


# ---------- the observer: layer 1 counts always, the agent only on a flag ----------
def _flag_own_work(pid, n=20):
    hub = Hub()
    hub.put(f"own:{pid}", {"cmd": n})
    hub.put(f"scan:{pid}", None)                     # the next tool call scans afresh


def test_observer_agent_runs_only_when_the_script_raised_a_flag(project, tf_home, tmp_path):
    base = start(project)
    bash = {**base, "tool_name": "Bash", "tool_input": {"command": "dir"}}
    assert "observer" not in ctx_text(run_hook("PostToolUse", bash))                        # nothing wrong: no agent
    log = project / ".project" / "state" / "observer" / "layer1.log"
    assert "own commands" in log.read_text(encoding="utf-8")                                   # but layer 1 wrote its line
    assert ".project/state/observer/" in (project / ".gitignore").read_text(encoding="utf-8")
    hub = Hub()
    pid = hub.projects()[0]["id"]
    _flag_own_work(pid)
    out = ctx_text(run_hook("PostToolUse", bash))
    assert 'subagent_type="taskflow:tf-observer"' in out and 'model="sonnet"' in out and "does the work itself" in out
    ticket = routing.TICKET_RE.search(out).group(1)
    digest = (project / ".project" / "state" / "observer" / f"{ticket}.txt").read_text(encoding="utf-8")
    assert "REASON" in digest and "OBSERVER DIGEST" in digest and "Online booking" in digest
    _flag_own_work(pid)
    assert "tf-observer" not in ctx_text(run_hook("PostToolUse", bash))                        # not again within 30 minutes
    prompt = f"TF-TICKET: {ticket}\nDigest for the report: .project/state/observer/{ticket}.txt"
    call = {**base, "tool_name": "Agent", "tool_input": {"prompt": prompt, "model": "sonnet", "effort": "medium", "subagent_type": "taskflow:tf-observer"}}
    assert run_hook("PreToolUse", call) == {}
    gitx.savepoint(project, "step")
    tracked = subprocess.run(["git", "-C", str(project), "ls-files"], capture_output=True, text=True).stdout
    assert "state/observer" not in tracked
    # in the app the agent hands its report back with a tool call and writes no closing text (2.0 saved 69 empty files)
    report = "[Task-Flow Observer]\nVerdict: problems found (1).\n1. The orchestrator edited files itself — 12 Edit, no agents. Do not copy the key sk-abcdefghijklmnop123456."
    atr = tmp_path / "agent-ob1.jsonl"
    atr.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in [
        {"type": "user", "message": {"content": prompt}},
        {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": ""}]}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "SubagentHandback", "input": {"message": report}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "content": "delivered"}]}}]) + "\n", encoding="utf-8")
    run_hook("SubagentStop", {**base, "agent_id": "ob1", "agent_type": "taskflow:tf-observer", "agent_transcript_path": str(atr),
                              "last_assistant_message": ""})
    files = list((tf_home / "observer").glob("*.md"))
    assert len(files) == 1
    text = files[0].read_text(encoding="utf-8")
    assert "Test project" in text and "edited files itself" in text and "sk-abc" not in text and "[hidden]" in text
    assert "gave no answer" not in text
    assert routing.Router(Hub()).ticket(ticket)["status"] == "pass"
    wake = ctx_text(run_hook("UserPromptSubmit", {**base, "prompt": "[Subagent hand-back] The report follows:\n  " + report}))
    assert "Do nothing about it" in wake
    ctx = tools.Ctx(str(project))
    r = tools.call(ctx, "tf_util", {"action": "observer_reports"})
    assert len(r["reports"]) == 1 and "Verdict" in r["reports"][0]["first_line"]
    assert tools.call(ctx, "tf_util", {"action": "observer_reports", "done": True})["moved_to_done"] == 1
    assert tools.call(ctx, "tf_util", {"action": "observer_reports"})["reports"] == []


def test_layer1_flags_reach_the_status_and_the_agent_can_be_switched_off(project):
    base = start(project)
    bash = {**base, "tool_name": "Bash", "tool_input": {"command": "dir"}}
    hub = Hub()
    pid = hub.projects()[0]["id"]
    hub.add_inbox(pid, "add export")
    hub.pending_inbox(pid, mark=True)
    hub.con.execute("UPDATE inbox SET delivered=? WHERE project_id=?", (db.now() - 20 * 60, pid))
    sc = observer.scan(hub, project, pid, "Test project", force=True)
    assert "addendum_stale" in sc["flags"] and sc["addenda_stale"] == [1]
    assert "addendum not taken into account" in tools.call(tools.Ctx(str(project)), "tf_status", {})["observer_flags"]
    config.update({"observer": {"agent": False}})
    _flag_own_work(pid)
    assert "tf-observer" not in ctx_text(run_hook("PostToolUse", bash))
    run_hook("UserPromptSubmit", {**base, "prompt": "[mode: discussion] let's discuss"})
    config.update({"observer": {"agent": True}})
    _flag_own_work(pid)
    assert "tf-observer" not in ctx_text(run_hook("PostToolUse", bash))                        # a talk is not work


def test_observer_digest_reads_the_chat_cheaply(project, tmp_path):
    now = time.time()
    iso = lambda t: time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + ".000Z"  # noqa: E731
    rows = [
        {"type": "user", "timestamp": iso(now - 5000), "message": {"content": "an old message before the window"}},
        {"type": "user", "timestamp": iso(now - 600), "message": {"content": "why did you stop? token sk-abcdefghijklmnop123456"}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {}}, {"type": "tool_use", "name": "Bash", "input": {}},
                                                      {"type": "tool_use", "name": "mcp__plugin_taskflow_tf__tf_next", "input": {}},
                                                      {"type": "tool_use", "name": "Agent", "input": {"subagent_type": "taskflow:tf-executor", "model": "haiku"}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True, "content": "exit code 1: no such file"}]}},
        {"type": "assistant", "isSidechain": True, "message": {"content": [{"type": "text", "text": "this is the subagent speaking"}]}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "Did step 1.1. Remaining: 1.2, 1.3."}]}},
        {"type": "user", "timestamp": iso(now - 60), "message": {"content": "[Subagent hand-back] executor report"}},
    ]
    tr = tmp_path / "chat.jsonl"
    tr.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    ts = observer.turns(tr, now - 1200)
    assert len(ts) == 2 and ts[0]["owner"] and not ts[1]["owner"]
    assert ts[0]["tools"]["Bash"] == 2 and ts[0]["tools"]["tf_next"] == 1 and ts[0]["agents"] == ["tf-executor/haiku"]
    assert len(ts[0]["errors"]) == 1 and ts[0]["end"].startswith("Did step")
    hub = Hub()
    pid = hub.register_project(project)["id"]
    hub.touch_session("s1", pid, str(tr))
    text = observer.digest(hub, project, pid, "Test project", "s1", now - 1200)
    assert 'OWNER wrote: "why did you stop?' in text and "sk-abc" not in text and "Bash×2" in text
    assert "WAKE-UP" in text and "Remaining: 1.2, 1.3." in text and "subagent speaking" not in text and "old message" not in text


# ---------- the panel is told the truth ----------
def test_state_says_what_the_chat_is_really_doing(project):
    from tf import dispatcher
    base = start(project)
    q = {"path": str(project), "session": "s1"}
    s = dispatcher.state(Hub(), q)
    assert s["working"] and s["activity"]["kind"] == "working"
    run_hook("Stop", {**base, "background_tasks": [{"type": "subagent", "status": "running", "description": "executor: a.py"}]})
    s = dispatcher.state(Hub(), q)
    assert s["working"] and s["activity"]["kind"] == "background" and "a.py" in s["activity"]["text"]     # silent, but not dead
    for _ in range(4):
        run_hook("Stop", {**base, "background_tasks": []})
    s = dispatcher.state(Hub(), q)
    assert not s["working"] and s["activity"]["kind"] == "stalled"


def test_boundaries_keep_the_dot_and_pre_task_save_leaves_a_clean_tree(project):
    from tf import checks
    gitx.savepoint(project, "start")
    (project / ".gitignore").write_text("*.log\n", encoding="utf-8")
    (project / "a.py").write_text("x = 1\n", encoding="utf-8")
    b = checks.boundaries(project, gitx.head(project), ["a.py"])
    assert b["outside"] == [".gitignore"] and "a.py" in b["changed"]
    ctx = tools.Ctx(str(project))
    tools.call(ctx, "tf_task", {"action": "create", "title": "Task", "phases": PLAN})
    r = tools.call(ctx, "tf_save", {"message": "point before task", "kind": "pre-task"})
    status = subprocess.run(["git", "-C", str(project), "status", "--porcelain"], capture_output=True, text=True).stdout
    assert status.strip() == "" and Store(project).current_task()["base_commit"] == r["hash"]


def test_a_check_command_can_never_hang_the_tool(project):
    """A check that starts a server (or just never ends) used to hang tf_check — and the whole chat — past its own time limit."""
    import sys
    from tf import checks
    py = sys.executable.replace("\\", "/")
    # the command never ends and has a child of its own
    forever = f'"{py}" -c "import subprocess,sys,time; subprocess.Popen([sys.executable,\'-c\',\'import time; time.sleep(120)\']); print(1, flush=True); time.sleep(120)"'
    t0 = time.time()
    r = checks.run(forever, project, timeout=5)
    assert time.time() - t0 < 40 and r["timed_out"] and not r["ok"] and r["code"] == 124 and "did not finish in" in r["digest"]
    # the command ends, but what it started lives on and keeps the output open
    leaves = f'"{py}" -c "import subprocess,sys; subprocess.Popen([sys.executable,\'-c\',\'import time; time.sleep(30)\']); print(\'started ok\')"'
    t0 = time.time()
    r = checks.run(leaves, project, timeout=20)
    assert time.time() - t0 < 15 and r["ok"] and "started ok" in r["digest"]
    # a command that waits for input gets none instead of waiting for ever
    r = checks.run(f'"{py}" -c "import sys; print(len(sys.stdin.read()))"', project, timeout=20)
    assert r["ok"] and r["digest"] == "0"
    out = tools.call(tools.Ctx(str(project)), "tf_check", {"cmd": forever, "timeout": 5})
    assert out["ok"] is False and "timed_out" in out["tests"]


def test_observer_is_not_requested_again_in_a_chat_that_cannot_launch_it(project):
    base = start(project)
    bash = {**base, "tool_name": "Bash", "tool_input": {"command": "dir"}}
    hub = Hub()
    pid = hub.projects()[0]["id"]

    def stretch():
        _flag_own_work(pid)
        Hub().put(f"observer_last:{pid}", db.now() - 40 * 60)

    stretch()
    assert "tf-observer" in ctx_text(run_hook("PostToolUse", bash))        # asked once…
    stretch()
    assert "tf-observer" not in ctx_text(run_hook("PostToolUse", bash))    # …nothing was launched: an old chat, leave it alone
    run_hook("SessionStart", {"session_id": "s2", "cwd": str(project)})    # a new chat has the agent
    run_hook("UserPromptSubmit", {"session_id": "s2", "cwd": str(project), "prompt": "[mode: continue]"})
    stretch()
    assert "tf-observer" in ctx_text(run_hook("PostToolUse", {**bash, "session_id": "s2"}))


# ---------- holes found by the cold critic (night of 06.12) ----------
def test_a_report_that_only_quotes_the_observer_mark_is_still_handled(project):
    base = start(project)
    quoted = "[Subagent hand-back] The report follows:\n  Did step 1.1. In observer.py the marker [Task-Flow Observer] is now at the start."
    assert "Do nothing about it" not in ctx_text(run_hook("UserPromptSubmit", {**base, "prompt": quoted}))
    real = "[Subagent hand-back] The report follows:\n  [Task-Flow Observer]\n  Verdict: all went fine."
    assert "Do nothing about it" in ctx_text(run_hook("UserPromptSubmit", {**base, "prompt": real}))


def test_a_background_agent_is_refused_instead_of_asked(project):
    base = {"session_id": "s1", "cwd": str(project), "tool_name": "PowerShell", "tool_input": {"command": "Remove-Item C:\\Backups\\x -Recurse"}}
    run_hook("UserPromptSubmit", {"session_id": "s1", "cwd": str(project), "prompt": "delete the old backups"})
    assert run_hook("PreToolUse", base)["hookSpecificOutput"]["permissionDecision"] == "ask"          # the owner is at the screen
    d = run_hook("PreToolUse", {**base, "agent_id": "sub1"})["hookSpecificOutput"]
    assert d["permissionDecision"] == "deny" and "in the report" in d["permissionDecisionReason"]          # nobody to answer a dialog
    hist = {**base, "tool_name": "Bash", "tool_input": {"command": "git reset " + "--hard"}, "agent_id": "sub1"}
    assert run_hook("PreToolUse", hist)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_background_work_is_trusted_only_for_a_while(project):
    base = start(project)
    server = [{"id": "sh1", "type": "shell", "status": "running", "command": "npm run dev"}]
    assert run_hook("Stop", {**base, "background_tasks": server}) == {}                                # just started: fine
    Hub().put("bg_seen:s1", {"sh1": db.now() - 31 * 60})
    assert run_hook("Stop", {**base, "background_tasks": server})["decision"] == "block"              # a dev server never "comes back"
    agent = [{"id": "ag1", "type": "subagent", "status": "running", "description": "executor 1.2"}]
    Hub().put("bg_seen:s1", {"ag1": db.now() - 90 * 60})
    st = Store(project)
    st.set_step(st.next_steps()["steps"][0]["id"], "done")
    st.close()
    assert run_hook("Stop", {**base, "background_tasks": agent}) == {}                                 # a long agent is still an agent
    Hub().put("bg_seen:s1", {"ag1": db.now() - 121 * 60})
    assert run_hook("Stop", {**base, "background_tasks": agent})["decision"] == "block"               # two hours: it hangs


def test_one_step_never_gets_two_executors(project):
    ctx = tools.Ctx(str(project))
    tools.call(ctx, "tf_task", {"action": "create", "title": "Task", "phases": PLAN})
    step = tools.call(ctx, "tf_next", {})["steps"][0]
    d = tools.call(ctx, "tf_dispatch", {"role": "executor", "step_id": step["id"]})
    Hub().con.execute("UPDATE ticket SET agent_id='ag1' WHERE id=?", (d["ticket"],))
    try:
        tools.call(tools.Ctx(str(project)), "tf_dispatch", {"role": "executor", "step_id": step["id"]})
        assert False, "a second executor on the same step"
    except tools.ToolError as e:
        assert "already being worked on" in str(e)
    tools.call(tools.Ctx(str(project)), "tf_result", {"ticket": d["ticket"], "outcome": "cancelled"})
    assert tools.call(tools.Ctx(str(project)), "tf_dispatch", {"role": "executor", "step_id": step["id"]})["ticket"] != d["ticket"]


def test_an_overdue_question_goes_to_the_arbiter_instead_of_waiting_till_morning(project):
    base = start(project)
    hub = Hub()
    pid = hub.projects()[0]["id"]
    qid = hub.ask(pid, "Store photos on disk or in the cloud?", ["disk", "cloud"])
    st = Store(project)
    st.set_task(st.current_task()["id"], status="waiting", wait_reason="answer about photos")
    st.close()
    assert run_hook("Stop", {**base, "background_tasks": []}) == {}                                    # asked a minute ago: wait
    hub.con.execute("UPDATE question SET ts=ts-? WHERE id=?", (31 * 60, qid))
    out = run_hook("Stop", {**base, "background_tasks": []})
    assert out["decision"] == "block" and "role=arbiter" in out["reason"] and f"id={qid}" in out["reason"]
    assert run_hook("Stop", {**base, "background_tasks": []}) == {}                                    # said once; no loop


def test_words_deep_in_a_failed_test_log_do_not_repeat_the_run(project):
    import sys
    from tf import checks
    py = sys.executable.replace("\\", "/")
    code = "print('connection reset by peer'); [print('line', i) for i in range(30)]; print('2 failed'); raise SystemExit(1)"
    t0 = time.time()
    r = checks.run(f'"{py}" -c "{code}"', project, timeout=30)
    assert not r["ok"] and not r["transient"] and time.time() - t0 < 4
