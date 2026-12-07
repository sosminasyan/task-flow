"""Task-Flow 2.1: the watchdog, the limit gate, urgent and forgotten additions, notices to the owner, spending from transcripts."""
import json
import time

import pytest
from conftest import PLAN, run_hook

from tf import config, db, dispatcher, ledger, notify, observer, tools, watch
from tf.hub import Hub
from tf.store import Store


def ctx_text(out: dict) -> str:
    return out.get("hookSpecificOutput", {}).get("additionalContext", "")


def start(project):
    st = Store(project)
    st.create_task("Online booking", "complex", phases=PLAN)
    st.close()
    base = {"session_id": "s1", "cwd": str(project)}
    run_hook("SessionStart", base)
    run_hook("UserPromptSubmit", {**base, "prompt": "[mode: development] make online booking"})
    return base, Hub().projects()[0]["id"]


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(notify, "toast_async", lambda t, b: out.append((t, b)) or True)
    monkeypatch.setattr(notify, "toast", lambda t, b: out.append((t, b)) or True)
    return out


# ---------- notices to the owner ----------
def test_a_question_reaches_the_owner_from_the_tool_itself(project, sent):
    r = tools.call(tools.Ctx(str(project)), "tf_inbox", {"action": "ask", "text": "Which button color?", "options": ["green", "blue"]})
    assert r["question_id"] and sent and "Which button color?" in sent[0][1] and "Test project" in sent[0][0]
    pid = Hub().projects()[0]["id"]
    assert any(e["kind"] == "notify" and e["data"]["kind"] == "question" for e in Hub().events(0, pid))


def test_a_question_nobody_answers_is_told_again_and_overdue_ones_go_to_the_arbiter(project, sent):
    base, pid = start(project)
    hub = Hub()
    q1 = hub.ask(pid, "Need access to the server", model_can_decide=False)
    q2 = hub.ask(pid, "Which font?", model_can_decide=True)
    hub.con.execute("UPDATE question SET ts=? WHERE id IN (?,?)", (db.now() - 40 * 60, q1, q2))
    observer.scan(hub, project, pid, "Test project", force=True)
    assert any("Need access" in b for _, b in sent)                        # the owner is told again
    n = len(sent)
    observer.scan(hub, project, pid, "Test project", force=True)
    assert len(sent) == n                                                   # not on every scan
    out = ctx_text(run_hook("PostToolUse", {**base, "tool_name": "Read", "tool_input": {}}))
    assert f"#{q2}" in out and "arbiter" in out and f"#{q1}" not in out    # the timer is code, not hope


# ---------- additions ----------
def test_urgent_addition_comes_first_with_its_mark(project):
    base, pid = start(project)
    hub = Hub()
    hub.add_inbox(pid, "ordinary: change the color")
    hub.add_inbox(pid, "redo the login — it does not work", kind="force")
    out = ctx_text(run_hook("PostToolUse", {**base, "tool_name": "mcp__plugin_taskflow_tf__tf_next", "tool_input": {}}))
    assert out.index("URGENT") < out.index("ordinary") and "put the current step aside" in out


def test_an_addition_delivered_but_not_taken_in_is_not_lost(project):
    base, pid = start(project)
    hub = Hub()
    hub.add_inbox(pid, "turn off the logs every 15 minutes")
    run_hook("PostToolUse", {**base, "tool_name": "Read", "tool_input": {}})            # delivered…
    out = run_hook("Stop", {**base, "background_tasks": [{"type": "subagent", "status": "running", "description": "executor"}]})
    assert out["decision"] == "block" and "#1" in out["reason"] and "tf_inbox action=done id=1" in out["reason"]
    hub.con.execute("UPDATE inbox SET delivered=? WHERE id=1", (db.now() - 11 * 60,))
    assert "not taken into account" in ctx_text(run_hook("PostToolUse", {**base, "tool_name": "Read", "tool_input": {}}))   # …and again later
    tools.call(tools.Ctx(str(project)), "tf_inbox", {"action": "done", "id": 1})
    assert run_hook("Stop", {**base, "background_tasks": [{"type": "subagent", "status": "running", "description": "x"}]}) == {}


def test_other_chats_and_schedules_are_not_the_owner(project):
    base, pid = start(project)
    Hub().set_flag(pid, "stop", "1")
    for p in ('<cross-session-message from="Watchman">continue</cross-session-message>',
              '<scheduled-task name="tf-watchdog">This is an automated run</scheduled-task>',
              "<task-notification>\n<task-id>x</task-id>"):
        run_hook("UserPromptSubmit", {**base, "prompt": p})
        assert Hub().flag(pid, "stop") in ("1", "told")


# ---------- the limit ----------
def test_no_new_agent_past_the_five_hour_limit(project, sent):
    base, pid = start(project)
    hub = Hub()
    from tf.usage import Usage
    Usage(hub).record_limits([{"kind": "five_hour", "percent": 93, "resets_at": "2099-01-01T10:00:00Z"}])
    ctx = tools.Ctx(str(project))
    step = tools.call(ctx, "tf_next", {})["steps"][0]
    with pytest.raises(tools.ToolError) as e:
        tools.call(ctx, "tf_dispatch", {"role": "executor", "step_id": step["id"]})
    assert "limit" in str(e.value) and "the watchman will resume" in str(e.value)
    assert observer.limit_wait(hub)["percent"] == 93 and any("limit" in b for _, b in sent)
    out = run_hook("Stop", {**base, "background_tasks": []})
    assert out == {} and Hub().get("activity:s1")["kind"] == "limit"          # waiting for the reset is an honest end
    # stale figures are not trusted
    hub.put("limit_wait", None)
    hub.con.execute("UPDATE limit_sample SET ts=?", (db.now() - 3 * 3600,))
    assert tools.call(ctx, "tf_dispatch", {"role": "executor", "step_id": step["id"]})["ticket"]


# ---------- the stop guard ----------
def test_the_stop_guard_cannot_be_kept_busy_by_notes(project):
    base, pid = start(project)
    ctx = tools.Ctx(str(project))
    assert run_hook("Stop", {**base, "background_tasks": []})["decision"] == "block"
    for i in range(3):                                   # a note on each return is not progress
        tools.call(ctx, "tf_log", {"text": f"note {i}"})
        out = run_hook("Stop", {**base, "background_tasks": []})
    assert out == {} and Hub().get("activity:s1")["kind"] == "stalled"


def test_stop_refuses_new_agents(project):
    base, pid = start(project)
    Hub().set_flag(pid, "stop", "1")
    d = run_hook("PreToolUse", {**base, "tool_name": "Agent", "tool_input": {"prompt": "x", "subagent_type": "Explore"}})
    assert d["hookSpecificOutput"]["permissionDecision"] == "deny" and "Stop" in d["hookSpecificOutput"]["permissionDecisionReason"]
    with pytest.raises(tools.ToolError):
        tools.call(tools.Ctx(str(project)), "tf_dispatch", {"role": "scout", "task": "find"})


# ---------- the phase is saved as done only after its review ----------
def test_phase_save_waits_for_the_review(project):
    ctx = tools.Ctx(str(project))
    tools.call(ctx, "tf_task", {"action": "create", "title": "Task", "phases": PLAN})
    step = tools.call(ctx, "tf_next", {})["steps"][0]
    d = tools.call(ctx, "tf_dispatch", {"role": "executor", "step_id": step["id"]})
    tools.call(ctx, "tf_result", {"ticket": d["ticket"], "outcome": "pass", "note": "check not possible: there is no code in the test"})
    with pytest.raises(tools.ToolError) as e:
        tools.call(ctx, "tf_save", {"message": "phase 1", "kind": "phase"})
    assert "after the phase review" in str(e.value)
    r = tools.call(ctx, "tf_review", {"since": "HEAD"})
    assert r["steps"] and r["steps"][0]["model"] == "sonnet:medium"         # every accepted step goes to the reviewer
    rv = tools.call(ctx, "tf_dispatch", {"role": "reviewer", "task": "review of phase 1"})
    tools.call(ctx, "tf_result", {"ticket": rv["ticket"], "outcome": "pass", "note": "no remarks"})
    assert "hash" in tools.call(ctx, "tf_save", {"message": "phase 1", "kind": "phase"})


# ---------- the watchdog ----------
def test_watchdog_nudges_a_stalled_chat_then_tells_the_owner(project, sent):
    base, pid = start(project)
    hub = Hub()
    r = watch.check(hub)
    assert [p["state"] for p in r["projects"]] == ["working"] and watch.render(r, hub).startswith("ALL OK")
    old = db.now() - 25 * 60
    hub.con.execute("UPDATE event SET ts=? WHERE project_id=?", (old, pid))
    hub.con.execute("UPDATE session SET seen=? WHERE project_id=?", (old, pid))
    hub.put("activity:s1", {"ts": old, "kind": "blocked", "text": "x"})
    text = watch.render(watch.check(hub), hub)
    assert text.startswith(f"CONTINUE {project} {pid}")
    for i in range(3):
        watch.nudged(pid, hub)
        kv = hub.get(f"watch:{pid}")
        kv["last"] = db.now() - 11 * 60
        hub.put(f"watch:{pid}", kv)
        hub.con.execute("UPDATE event SET ts=? WHERE project_id=?", (old, pid))
        hub.con.execute("UPDATE session SET seen=? WHERE project_id=?", (old, pid))
    r = watch.check(hub)
    assert r["projects"][0]["state"] == "failed" and any("Cannot wake" in b for _, b in sent)
    assert "CONTINUE" not in watch.render(r, hub)                          # and it does not knock again
    assert (watch.paths.home() / "watch-log.md").exists()
    st = watch.status(hub)
    assert st["on"] and st["interventions"] == 3 and "tf-watchdog" in st["prompt"] and "watch.py" in st["prompt"]


def test_watchdog_leaves_alone_who_waits_for_the_owner_or_the_limit_or_agents(project):
    base, pid = start(project)
    hub = Hub()
    old = db.now() - 25 * 60
    hub.con.execute("UPDATE event SET ts=? WHERE project_id=?", (old, pid))
    hub.con.execute("UPDATE session SET seen=? WHERE project_id=?", (old, pid))
    hub.put("activity:s1", {"ts": old, "kind": "background", "text": "executor 1.2 is working"})
    assert watch.check(hub)["projects"][0]["state"] == "working"               # agents in the background: not a stall
    hub.put("activity:s1", {"ts": old, "kind": "blocked", "text": "x"})
    hub.set_flag(pid, "stop", "1")
    assert watch.check(hub)["projects"][0]["state"] == "stopped"
    hub.clear_flag(pid, "stop")
    hub.put("limit_wait", {"percent": 95, "until": "10:00", "until_ts": db.now() + 3600})
    assert watch.check(hub)["projects"][0]["state"] == "limit"
    hub.put("limit_wait", {"percent": 95, "until": "10:00", "until_ts": db.now() - 60})    # the limit came back
    assert watch.check(hub)["projects"][0]["do"] == "nudge" and not hub.get("limit_wait")


def test_the_panel_sees_busy_from_the_store(project):
    base, pid = start(project)
    hub = Hub()
    hub.put("activity:s1", {"ts": db.now() - 30 * 60, "kind": "owner", "text": "x"})
    hub.con.execute("INSERT INTO ticket(id,ts,project_id,role,model,slot,agent_id) VALUES('abcdef0123',?,?,'executor','sonnet','sonnet:medium','ag9')",
                    (db.now() - 300, pid))
    s = dispatcher.state(hub, {"path": str(project), "session": "s1"})
    assert s["busy"] and s["working"] and "executor" in s["busy_why"]
    a = dispatcher.agents(hub, {"path": str(project)})
    assert a["now"][0]["ticket"] == "abcdef0123" and a["history"] == []


# ---------- spending from the transcripts ----------
def test_ledger_counts_each_reply_once(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    proj = "C:\\Work\\my proj"
    d = tmp_path / "claude" / "projects" / ledger.slug(proj)
    (d / "sess" / "subagents").mkdir(parents=True)
    ts = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + ".000Z"

    def line(mid, model, out, side=False):
        return json.dumps({"type": "assistant", "isSidechain": side, "timestamp": ts,
                           "message": {"id": mid, "model": model, "usage": {"input_tokens": 10, "output_tokens": out,
                                                                           "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 0}}})
    # one message written as three lines (three content blocks) — counted once
    (d / "sess.jsonl").write_text("\n".join([line("m1", "claude-opus-5-5", 50)] * 3 + [line("m2", "claude-opus-5-5", 70)]) + "\n", encoding="utf-8")
    (d / "sess" / "subagents" / "agent-a1.jsonl").write_text(line("m3", "claude-sonnet-5-5", 400, True) + "\n", encoding="utf-8")
    (d / "sess" / "subagents" / "agent-a1.meta.json").write_text(json.dumps({"agentType": "taskflow:tf-executor"}), encoding="utf-8")
    s = ledger.summary(proj, None)
    by_model = {m["key"]: m for m in s["by_model"]}
    by_role = {m["key"]: m for m in s["by_role"]}
    assert by_model["opus"]["calls"] == 2 and by_model["opus"]["output"] == 120 and by_model["sonnet"]["calls"] == 1
    assert by_role["executor"]["output"] == 400 and by_role["orchestrator"]["calls"] == 2
    assert s["total"]["percent"] is None and "no data" in s["percent_note"]
    # a new line later is read from the tail only, and still once
    with open(d / "sess.jsonl", "a", encoding="utf-8") as f:
        f.write(line("m2", "claude-opus-5-5", 70) + "\n" + line("m4", "claude-opus-5-5", 5) + "\n")
    assert {m["key"]: m for m in ledger.summary(proj, None)["by_model"]}["opus"]["calls"] == 3
