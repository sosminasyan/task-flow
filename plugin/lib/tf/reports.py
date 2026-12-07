"""Reports built from data by a template — the model does not spend tokens composing them."""
from __future__ import annotations

import time

from . import db, paths
from .usage import Usage


def task_report(ctx, task_id: int | None = None, write: bool = True) -> dict:
    st = ctx.store()
    tid = task_id or (st.current_task() or {}).get("id")
    if not tid:
        last = db.row(st.con, "SELECT id FROM task ORDER BY updated DESC LIMIT 1")
        if not last:
            return {"text": "No tasks yet."}
        tid = last["id"]
    v = st.task_view(tid)
    pid = ctx.pid()
    steps = [s for p in v["phases"] for s in p["steps"]]
    done = [s for s in steps if s["status"] == "done"]
    not_done = [s for s in steps if s["status"] != "done"]
    tickets = db.rows(ctx.hub.con, "SELECT * FROM ticket WHERE project_id=? AND task_id=? ORDER BY ts", (pid, tid))
    fails = [t for t in tickets if t["status"] in ("fail", "late_fail")]
    by_model: dict[str, int] = {}
    for t in tickets:
        by_model[t["slot"]] = by_model.get(t["slot"], 0) + 1
    pct = Usage(ctx.hub).task_percent(pid, tid)
    decisions = st.journal(tid, kinds=("decision",), last=15)
    finished = v["status"] == "done"
    L = [f"# {time.strftime('%H:%M')} — {'Task done' if finished else 'Task report'}: {v['title']}",
         f"Done: {v['progress']['percent']}% ({len(done)} of {len(steps)} steps)" + (f", phase {v['progress']['phase']} of {v['progress']['phases']}" if v["progress"]["phases"] else ""),
         f"Usage: {'≈' + str(pct) + '% of the weekly limit (estimate)' if pct is not None else 'calibrating, the percent will appear later'}", ""]
    L.append("What is done:")
    L += [f"- {s['n']} {s['title']}" for s in done] or ["- nothing yet"]
    if not_done:
        word = {"todo": "not started", "doing": "in progress", "failed": "failed", "skipped": "skipped"}
        L += ["", "Not done:"] + [f"- {s['n']} {s['title']} — {word.get(s['status'], s['status'])}" for s in not_done]
    L += ["", "Is everything done: " + ("yes, all plan steps are closed" if not not_done else f"no, steps left: {len(not_done)}")]
    if fails:
        L += ["", "Difficulties:"] + [f"- {t['slot']} failed: {t['note'][:160] or 'reason not recorded'}" for t in fails[:8]]
    if decisions:
        L += ["", "Decided without asking:"] + [f"- {d['text']}" for d in decisions]
    if by_model:
        L += ["", "Who worked: " + ", ".join(f"{m} ×{n}" for m, n in sorted(by_model.items(), key=lambda x: -x[1]))]
    L += ["", f"State: {v['stopped_at'] or '—'}"]
    text = "\n".join(L) + "\n"
    out = {"text": text, "percent": v["progress"]["percent"]}
    if write:
        d = paths.project_dir(st.root) / "reports" / time.strftime("%Y-%m")
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"{time.strftime('%Y-%m-%d_%H-%M')}_{'gotovo' if finished else 'otchet'}-{tid:04d}.md"
        f.write_text(text, encoding="utf-8", newline="\n")
        out["file"] = f.relative_to(st.root).as_posix()
        ctx.hub.event(pid, "report", {"task": tid, "file": out["file"], "percent": out["percent"]})
    return out
