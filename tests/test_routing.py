import json

import pytest

from tf import config, routing
from tf.hub import Hub

STEP_LOW = {"id": 1, "complexity": 2, "risk": 0, "kind": "code", "label": "1.1"}
STEP_MID = {"id": 3, "complexity": 3, "risk": 0, "kind": "code", "label": "1.3"}
STEP_HIGH = {"id": 4, "complexity": 5, "risk": 0, "kind": "code", "label": "1.4"}
STEP_LOW_RISK = {"id": 2, "complexity": 1, "risk": 1, "kind": "code", "label": "2.1"}


def router():
    return routing.Router(Hub())


def slot(d):
    return config.slot_key({"model": d["model"], "effort": d.get("effort")})


def test_the_table_decides_not_a_formula():
    r = router()
    assert slot(r.dispatch("p", "executor", 1, STEP_LOW)) == "sonnet:medium"
    assert slot(r.dispatch("p", "executor", 1, STEP_MID)) == "opus:medium"
    d = r.dispatch("p", "executor", 1, STEP_HIGH)
    assert slot(d) == "opus:high" and d["review"] == "now"
    d = r.dispatch("p", "executor", 1, STEP_LOW_RISK)           # risk beats "simple": strong model, review at once
    assert slot(d) == "opus:high" and d["review"] == "now"


def test_statistics_never_move_the_table():
    r = router()
    for i in range(12):                                         # sonnet fails low steps again and again
        d = r.dispatch("p", "executor", 1, {"id": 100 + i, "complexity": 2, "risk": 0, "kind": "code", "label": "x"})
        r.close(d["ticket"], "fail", "bugs")
    assert slot(r.dispatch("p", "executor", 1, {"id": 999, "complexity": 2, "risk": 0, "kind": "code", "label": "y"})) == "sonnet:medium"
    assert r.policy()["low"].startswith("sonnet:medium")


def test_one_failure_moves_one_rung_up_until_ladder_ends():
    r = router()
    seen = []
    for _ in range(6):
        d = r.dispatch("p", "executor", 1, STEP_LOW)
        if d.get("escalate"):
            break
        seen.append(slot(d))
        r.close(d["ticket"], "fail", "tests failed")
    assert seen == ["sonnet:medium", "opus:medium", "opus:high", "opus:xhigh"]
    assert r.dispatch("p", "executor", 1, STEP_LOW)["escalate"]


def test_haiku_never_writes_code():
    with pytest.raises(config.ConfigError):
        routing.check_row("low", {"model": "haiku"})
    config.set_ladder([{"model": "haiku"}, {"model": "sonnet", "effort": "medium"}, {"model": "opus", "effort": "high"}])
    assert [s["model"] for s in routing.ladder()] == ["sonnet", "opus"]
    assert router().dispatch("p", "scout")["model"] == "haiku"          # a scout may be cheap: it writes nothing


def test_project_table_overrides_the_defaults(tmp_path):
    root = tmp_path / "proj"
    (root / ".project").mkdir(parents=True)
    hub = Hub()
    pid = hub.register_project(root)["id"]
    routing.set_project_row(root, "low", {"model": "opus", "effort": "medium"}, "in this project simple work also goes to Opus")
    r = routing.Router(hub)
    assert slot(r.dispatch(pid, "executor", 1, STEP_LOW)) == "opus:medium"
    assert slot(r.dispatch("other", "executor", 1, STEP_LOW)) == "sonnet:medium"     # other projects keep the defaults
    data = json.loads((root / ".project" / "routing.json").read_text(encoding="utf-8"))
    assert data["table"]["low"]["model"] == "opus" and data["why"]
    with pytest.raises(config.ConfigError):
        routing.set_project_row(root, "risk", {"review": "phase_end"}, "want no review")


def test_blame_counts_late_bug_as_failure():
    r = router()
    d = r.dispatch("p", "executor", 1, STEP_LOW)
    r.close(d["ticket"], "pass")
    assert r.stats()[("low", "sonnet:medium")]["ok"] == 1
    assert r.blame("p", 1, "review found a hole")["status"] == "late_fail"
    assert r.stats()[("low", "sonnet:medium")]["ok"] == 0


def test_ticket_is_enforced_on_agent_call():
    r = router()
    d = r.dispatch("p", "architect")
    prompt = f"TF-TICKET: {d['ticket']}\ndesign it"
    assert d["model"] == "fable" and d["effort"] == "xhigh"           # Fable: only the architect, for the hardest decisions
    assert r.verify_call(prompt, "fable", "xhigh", "taskflow:tf-architect") is None
    assert 'model="fable"' in r.verify_call(prompt, "sonnet", "xhigh")
    assert 'effort="xhigh"' in r.verify_call(prompt, "fable", None)
    assert "tf-architect" in r.verify_call(prompt, "fable", "xhigh", "taskflow:tf-executor")   # a ticket is for its role only
    assert r.verify_call("no ticket", "haiku", None) is None
    r.con.execute("UPDATE ticket SET agent_id='a1' WHERE id=?", (d["ticket"],))
    assert "One ticket — one launch" in r.verify_call(prompt, "opus", "xhigh")
    r.close(d["ticket"], "pass")
    assert "closed" in r.verify_call(prompt, "opus", "xhigh")


def test_profile_for_people_without_max():
    config.update({"profile": "economy"})
    r = router()
    assert r.dispatch("p", "architect")["model"] == "opus"
    assert [s["model"] for s in routing.ladder()] == ["sonnet", "opus", "opus"]
    config.set_role("architect", "sonnet", "high")
    assert routing.Router(Hub()).dispatch("p", "architect")["model"] == "sonnet"


def test_digest_and_summary_are_compact():
    r = router()
    for i in range(5):
        d = r.dispatch("p", "executor", 1, {"id": i, "complexity": 2, "risk": 0, "kind": "code", "label": "x"})
        r.con.execute("UPDATE ticket SET cost=30000 WHERE id=?", (d["ticket"],))
        r.close(d["ticket"], "pass")
    s = r.summary("p")
    assert s["steps"] == 5 and s["escalated_steps"] == 0
    assert len(r.digest()) < 3000 and "low | sonnet:medium | 5 | 100%" in r.digest()
