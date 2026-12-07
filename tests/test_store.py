import json

import pytest
from conftest import PLAN

from tf import paths
from tf.store import Store, StoreError


def test_plan_progress_and_next(project):
    st = Store(project)
    tid = st.create_task("Online booking", "complex", goal="Done when: booking works", phases=PLAN)
    assert st.progress(tid) == {"done": 0, "total": 5, "percent": 0, "phase": 1, "phases": 2}
    nxt = st.next_steps(group=True)
    assert [s["label"] for s in nxt["steps"]] == ["1.1", "1.2"]      # different files -> may run in parallel
    r = st.set_step(nxt["steps"][0]["id"], "done", "test passed")
    assert r["percent"] == 20 and not r["phase_done"]
    assert st._task(tid)["status"] == "active"
    assert "next 1.2" in st._task(tid)["stopped_at"]
    st.set_step(nxt["steps"][1]["id"], "done")
    check = st.next_steps()["steps"][0]
    assert check["is_check"] and st.set_step(check["id"], "done")["phase_done"]
    assert st.progress(tid)["phase"] == 2


def test_finish_refuses_unfinished(project):
    st = Store(project)
    tid = st.create_task("Task", phases=PLAN)
    with pytest.raises(StoreError):
        st.finish_task(tid)
    st.finish_task(tid, force=True)
    assert st.queue() == []
    assert list((project / ".project" / "tasks").glob("DONE_*.md"))


def test_replan_keeps_done_steps(project):
    st = Store(project)
    tid = st.create_task("Task", phases=PLAN)
    st.set_step(st.next_steps()["steps"][0]["id"], "done")
    st.set_plan(tid, [{"title": "Skeleton", "steps": ["Module a", "Module c"]}])
    v = st.task_view(tid)
    assert [(s["title"], s["status"]) for s in v["phases"][0]["steps"]] == [("Module a", "done"), ("Module c", "todo")]


def test_text_export_is_truth_after_git_revert(project):
    """Delete the database, or change the exported file (as git revert does): the store rebuilds from files."""
    st = Store(project)
    tid = st.create_task("Task", phases=PLAN)
    sid = st.next_steps()["steps"][0]["id"]
    snapshot = (paths.state_dir(project) / "task-0001.json").read_text(encoding="utf-8")
    st.set_step(sid, "done")
    assert st.progress(tid)["done"] == 1
    st.close()
    (paths.state_dir(project) / "task-0001.json").write_text(snapshot, encoding="utf-8")   # "git revert"
    st = Store(project)
    assert st.progress(tid)["done"] == 0
    st.close()
    for f in project.glob(".project/tf.db*"):
        f.unlink()
    st = Store(project)
    assert st.task_view(tid)["title"] == "Task" and st.progress(tid)["total"] == 5
    assert json.loads(snapshot)["task"]["title"] == "Task"


def test_queue_and_md_files(project):
    st = Store(project)
    st.create_task("First", phases=PLAN)
    st.create_task("Second", "small")
    q = (project / ".project" / "QUEUE.md").read_text(encoding="utf-8")
    assert "First" in q and "Second" in q
    md = next((project / ".project" / "tasks").glob("*first.md")).read_text(encoding="utf-8")
    assert "- [ ] 1.1 Module a" in md and "### Phase 2 — Logic" in md


def test_validation(project):
    st = Store(project)
    with pytest.raises(StoreError):
        st.create_task("X", "huge")
    with pytest.raises(StoreError):
        st.create_task("X", phases=[{"title": "P", "steps": [{"title": "a", "complexity": 9}]}])
