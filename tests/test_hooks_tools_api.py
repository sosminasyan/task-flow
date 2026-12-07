import json
import threading
import urllib.error
import urllib.request

import pytest
from conftest import PLAN, run_hook

from tf import config, dispatcher, routing, tools
from tf.hub import Hub, api_token
from tf.store import Store


def ctx_text(out: dict) -> str:
    return out.get("hookSpecificOutput", {}).get("additionalContext", "")


def test_session_start_gives_state_and_survives_compaction(project):
    st = Store(project)
    tid = st.create_task("Online booking", "complex", phases=PLAN)
    st.set_step(st.next_steps()["steps"][0]["id"], "done")
    st.close()
    out = ctx_text(run_hook("SessionStart", {"session_id": "s1", "cwd": str(project), "source": "startup"}))
    assert "Test project" in out and "Online booking" in out and "20%" in out and "1.2 Module b" in out and "RULES.md" in out
    out = ctx_text(run_hook("SessionStart", {"session_id": "s1", "cwd": str(project), "source": "compact"}))
    assert "compacted" in out and f"#{tid}" in out
    assert run_hook("SessionStart", {"session_id": "s2", "cwd": str(project.parent), "source": "startup"}) == {}   # not a project: silent


def test_addendum_stop_and_answers_reach_the_orchestrator_mid_work(project):
    run_hook("SessionStart", {"session_id": "s1", "cwd": str(project)})
    hub = Hub()
    pid = hub.projects()[0]["id"]
    hub.add_inbox(pid, "to the 10 tasks add an 11th: export to Excel")
    qid = hub.ask(pid, "Which button color?")
    hub.answer(qid, "green")
    hub.set_flag(pid, "stop", "1")
    out = ctx_text(run_hook("PostToolUse", {"session_id": "s1", "cwd": str(project), "tool_name": "Read", "tool_input": {}}))
    assert "export to Excel" in out and "green" in out and "STOP" in out
    assert run_hook("PostToolUse", {"session_id": "s1", "cwd": str(project), "tool_name": "Read", "tool_input": {}}) == {}   # delivered once
    run_hook("UserPromptSubmit", {"session_id": "s1", "cwd": str(project), "prompt": "go on"})
    assert Hub().flag(pid, "stop") is None                    # a new message from the owner lifts the stop


def test_destructive_commands_are_stopped_by_the_hook(project):
    base = {"session_id": "s1", "cwd": str(project)}
    d = run_hook("PreToolUse", {**base, "tool_name": "Bash", "tool_input": {"command": "git reset --hard HEAD~1"}})
    assert d["hookSpecificOutput"]["permissionDecision"] == "deny"
    # the owner is away: no window that would hang the chat for hours — a question to the owner instead, and other work
    ps = {**base, "tool_name": "PowerShell", "tool_input": {"command": "Remove-Item C:\\Backups\\x -Recurse"}}
    d = run_hook("PreToolUse", ps)["hookSpecificOutput"]
    assert d["permissionDecision"] == "deny" and "WAITING FOR THE OWNER" in d["permissionDecisionReason"]
    hub = Hub()
    q = hub.questions()[0]
    assert not q["model_can_decide"] and "Allow" in q["options"]
    assert run_hook("PreToolUse", ps)["hookSpecificOutput"]["permissionDecision"] == "deny" and len(Hub().questions()) == 1   # asked once
    hub.answer(q["id"], "Allow")
    assert run_hook("PreToolUse", ps)["hookSpecificOutput"]["permissionDecision"] == "ask"        # the owner answered: now the app's window
    pid = hub.projects()[0]["id"]
    assert Hub().get(f"confirm_wait:{pid}") and any(e["kind"] == "confirm.wait" for e in Hub().events(0, pid))
    # the owner wrote just now: the window at once
    run_hook("UserPromptSubmit", {**base, "prompt": "clean up"})
    d = run_hook("PreToolUse", {**base, "tool_name": "Bash", "tool_input": {"command": "rm prod.sqlite3"}})
    assert d["hookSpecificOutput"]["permissionDecision"] == "ask"
    assert run_hook("PreToolUse", {**base, "tool_name": "Bash", "tool_input": {"command": "pytest -q"}}) == {}
    # the list works even when the state database is unusable
    d = run_hook("PreToolUse", {**base, "tool_name": "Bash", "tool_input": {"command": "git push --force"}}, env={"TASKFLOW_HOME": "Z:\\nowhere\\x"})
    assert d["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_agent_call_must_match_ticket_and_usage_lands_on_it(project, tmp_path):
    ctx = tools.Ctx(str(project))
    tools.call(ctx, "tf_task", {"action": "create", "title": "Task", "phases": PLAN})
    step = tools.call(ctx, "tf_next", {})["steps"][0]
    d = tools.call(ctx, "tf_dispatch", {"role": "executor", "step_id": step["id"]})
    assert d["model"] == "sonnet" and d["effort"] == "medium" and d["subagent_type"] == "taskflow:tf-executor" and "TF-TICKET" in d["prompt"]
    assert "What to do: write a.py" in d["prompt"]
    base = {"session_id": "s1", "cwd": str(project), "tool_name": "Agent"}
    good = {"prompt": d["prompt"], "model": "sonnet", "effort": "medium", "subagent_type": d["subagent_type"]}
    wrong = run_hook("PreToolUse", {**base, "tool_input": {**good, "model": "opus"}})
    assert wrong["hookSpecificOutput"]["permissionDecision"] == "deny" and 'model="sonnet"' in wrong["hookSpecificOutput"]["permissionDecisionReason"]
    assert run_hook("PreToolUse", {**base, "tool_input": good}) == {}
    no_ticket = run_hook("PreToolUse", {**base, "tool_input": {"prompt": "do it", "subagent_type": "taskflow:tf-executor"}})
    assert no_ticket["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert run_hook("PreToolUse", {**base, "tool_input": {"prompt": "find", "subagent_type": "Explore"}}) == {}      # read-only helpers are free
    # an ordinary agent outside the tickets: refused in a project, unless the owner asked for it in this message
    gp = {**base, "tool_input": {"prompt": "do everything", "subagent_type": "general-purpose", "model": "opus"}}
    assert run_hook("PreToolUse", gp)["hookSpecificOutput"]["permissionDecision"] == "deny"
    run_hook("UserPromptSubmit", {"session_id": "s1", "cwd": str(project), "prompt": "run the agent directly and check README"})
    assert run_hook("PreToolUse", gp) == {}
    run_hook("UserPromptSubmit", {"session_id": "s1", "cwd": str(project), "prompt": "go on"})
    assert run_hook("PreToolUse", gp)["hookSpecificOutput"]["permissionDecision"] == "deny"
    run_hook("PostToolUse", {**base, "tool_input": good,
                             "tool_response": {"agentId": "ag1", "totalDurationMs": 60000, "usage": {"input_tokens": 1000, "output_tokens": 200}}})
    t = routing.Router(Hub()).ticket(d["ticket"])
    assert t["cost"] == 3 * (1000 + 200 * 5) and t["duration"] == 60 and t["agent_id"] == "ag1"
    # one ticket — one launch
    assert run_hook("PreToolUse", {**base, "tool_input": good})["hookSpecificOutput"]["permissionDecision"] == "deny"
    # fail -> the next rung comes back at once, with the reason of the failure in the prompt
    r = tools.call(ctx, "tf_result", {"ticket": d["ticket"], "outcome": "fail", "note": "tests are red"})
    assert r["next"]["model"] == "opus" and r["next"]["effort"] == "medium" and "tests are red" in r["next"]["prompt"]
    # accepted only after a check that really ran and passed
    with pytest.raises(tools.ToolError) as e:
        tools.call(ctx, "tf_result", {"ticket": r["next"]["ticket"], "outcome": "pass", "note": "ok"})
    assert "tf_check" in str(e.value)
    (project / "a.py").write_text("x = 1\n", encoding="utf-8")
    c = tools.call(ctx, "tf_check", {"step_id": step["id"]})
    assert c["ok"] and c["tests"]["ok"]
    r = tools.call(ctx, "tf_result", {"ticket": r["next"]["ticket"], "outcome": "pass", "note": "ok"})
    assert r["percent"] == 20
    # a step that cannot be checked by a command: an explicit reason instead
    step2 = tools.call(ctx, "tf_next", {})["steps"][0]
    d2 = tools.call(ctx, "tf_dispatch", {"role": "executor", "step_id": step2["id"]})
    assert tools.call(ctx, "tf_result", {"ticket": d2["ticket"], "outcome": "pass", "note": "check not possible: a module without code, text only"})["percent"] == 40


def test_incomplete_or_too_big_steps_are_refused_before_spending_tokens(project):
    ctx = tools.Ctx(str(project))
    with pytest.raises(tools.ToolError) as e:
        tools.call(ctx, "tf_task", {"action": "create", "title": "Task", "phases": [{"title": "P", "steps": [{"title": "Do it well"}]}]})
    assert "split into steps" in str(e.value) and "done_when" in str(e.value) and "check" in str(e.value)
    eight = {"title": "Whole module", "brief": {"do": "everything", "files": [f"f{i}.py" for i in range(8)], "done_when": "it works", "check": "pytest"}}
    with pytest.raises(tools.ToolError) as e:
        tools.call(ctx, "tf_task", {"action": "create", "title": "Task", "phases": [{"title": "P", "steps": [eight]}]})
    assert "8 files" in str(e.value) and "split into steps" in str(e.value)
    tools.call(ctx, "tf_task", {"action": "create", "title": "Task", "phases": PLAN})
    with pytest.raises(tools.ToolError):
        tools.call(ctx, "tf_task", {"action": "add_steps", "phase": 1, "steps": [eight]})
    # an old plan (made before 2.1) with a big step: the dispatch refuses it with the same words
    st = Store(project)
    st.add_steps(1, 2, [eight])
    big = [s for p in st.task_view(1)["phases"] for s in p["steps"] if s["title"] == "Whole module"][0]
    st.close()
    with pytest.raises(tools.ToolError) as e:
        tools.call(ctx, "tf_dispatch", {"role": "executor", "step_id": big["id"]})
    assert "Split" in str(e.value)


def test_long_message_is_saved_and_sent_to_summarizer(project):
    run_hook("SessionStart", {"session_id": "s1", "cwd": str(project)})
    long = "[mode: development] " + "Make me a bot for booking clients. " * 130
    out = ctx_text(run_hook("UserPromptSubmit", {"session_id": "s1", "cwd": str(project), "prompt": long}))
    assert "summarizer" in out and "coverage" in out and "Development" in out
    assert list((project / ".project" / "state" / "messages").glob("msg-0001*.txt"))
    out = ctx_text(run_hook("UserPromptSubmit", {"session_id": "s1", "cwd": str(project), "prompt": "[mode: discussion] how is it best to store?"}))
    assert "Discussion" in out and "summarizer" not in out


def test_subagent_reports_and_scheduled_prompts_are_not_the_owner(project):
    run_hook("SessionStart", {"session_id": "s1", "cwd": str(project)})
    hub = Hub()
    pid = hub.projects()[0]["id"]
    hub.set_flag(pid, "stop", "1")
    msgs = project / ".project" / "state" / "messages"
    for p in ("<agent-message from=\"a1\">\n[Subagent hand-back] The text below is the final report. " + "Report. " * 300,
              "[Task-Flow Observer — one-off assignment] " + "Check. " * 300):
        out = run_hook("UserPromptSubmit", {"session_id": "s1", "cwd": str(project), "prompt": p})
        assert "summarizer" not in ctx_text(out) if out else True
    assert Hub().flag(pid, "stop") in ("1", "told")           # delivered, but only the owner lifts the stop
    assert not list(msgs.glob("msg-*.txt")) if msgs.exists() else True


@pytest.fixture
def api(project):
    srv = dispatcher.serve(0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port, token = srv.server_address[1], api_token()

    def call(path, body=None, tok=token):
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode() if body is not None else None,
                                     headers={"X-TF-Token": tok, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode())
    yield call
    srv.shutdown()


def test_dispatcher_api_drives_everything_the_mod_needs(project, api):
    from urllib.parse import quote
    p = quote(str(project))
    assert api("/health", tok="")[0] == 200 and api(f"/state?path={p}", tok="bad")[0] == 403
    st = Store(project)
    st.create_task("Online booking", phases=PLAN)
    st.close()
    code, s = api(f"/state?path={p}&client=mod")
    assert code == 200 and s["project"]["name"] == "Test project" and s["task"]["title"] == "Online booking" and not s["working"]
    pid = s["project"]["id"]
    assert api("/inbox", {"project": pid, "text": "add export"})[1]["id"] == 1
    assert api("/stop", {"project": pid})[1]["stop"] and api("/stop", {"project": pid, "clear": True})[1]["stop"] is False
    qid = Hub().ask(pid, "Is a dark mode needed?", ["yes", "no"])
    assert api(f"/state?project={pid}")[1]["questions"][0]["options"] == ["yes", "no"]
    assert api("/answer", {"id": qid, "text": "yes"})[0] == 200 and not api(f"/state?project={pid}")[1]["questions"]
    # real limits and context from the app
    code, r = api("/sample", {"path": str(project), "session": "s1", "context_tokens": 650000,
                              "limits": [{"kind": "seven_day", "percent": 41.5}, {"kind": "five_hour", "percent": 12}]})
    assert r["context"]["level"] == "red"
    s = api(f"/state?project={pid}&session=s1")[1]
    assert s["limits"]["seven_day"]["percent"] == 41.5 and s["context"]["level"] == "red"
    # roles -> models are edited from the mod
    code, c = api("/config", {"role": "architect", "model": "opus", "effort": "xhigh"})
    assert c["roles"]["architect"] == {"model": "opus", "effort": "xhigh"} and "fable" in c["models"]
    assert api("/config", {"role": "architect", "model": "gpt"})[0] == 400
    assert api("/config", {"profile": "economy"})[1]["profile"] == "economy"
    config.update({"profile": "max"})
    assert api("/project", {"project": pid, "priority": "high"})[1]["project"]["priority"] == "high"
    assert api("/usage?project=" + pid)[1]["routing"]["policy"]["low"].startswith("sonnet:medium")
    assert api("/agents?project=" + pid)[1]["agents"] == []
    code, new = api("/project/new", {"name": "New bot", "path": str(project.parent / "newbot")})
    assert code == 200 and (project.parent / "newbot" / ".project" / "PASSPORT.md").exists()
    assert len(api("/projects")[1]["projects"]) == 2


def test_report_is_built_from_data(project):
    ctx = tools.Ctx(str(project))
    tools.call(ctx, "tf_task", {"action": "create", "title": "Task", "phases": PLAN})
    tools.call(ctx, "tf_step", {"step_id": 1, "status": "done", "note": "done"})
    tools.call(ctx, "tf_log", {"text": "took SQLite — simpler", "kind": "decision"})
    r = tools.call(ctx, "tf_util", {"action": "report"})
    assert "Done: 20%" in r["text"] and "took SQLite" in r["text"] and "Not done" in r["text"]
    assert (project / r["file"]).exists()
    s = tools.call(ctx, "tf_status", {})
    assert s["current"]["next_step"]["n"] == "1.2" and s["backups"] == "backup guard not installed"
    save = tools.call(ctx, "tf_save", {"message": "task: 1.1 — module a", "kind": "pre-task"})
    assert save["hash"] and "not installed" in save["backup"]
