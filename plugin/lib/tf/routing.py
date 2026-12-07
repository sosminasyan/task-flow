"""Who does the work: a plain table "class of work -> model, effort, review", and tickets.

2.1: the self-learning formula is gone. It priced attempts 10–25 times too low, jumped between models
from run to run and by construction sent risky middle steps to the weakest model. Now:

    low  (by pattern, docs, config) -> sonnet · medium, review at the end of the phase
    mid                              -> opus · medium,   review at the end of the phase
    high                             -> opus · high,     review at once
    risk (money, data, rights, migrations, server) -> opus · high, review at once by an independent reviewer

The table's defaults live in ~/.taskflow/config.json (routing.table); a project may override any row in
its own `.project/routing.json` (it travels with the project, in git). Statistics of tickets are still
collected — only to be shown to the owner and the analyst; they never change the table by themselves.
A failure moves a step one rung up the escalation ladder. Haiku writes no code.
"""
from __future__ import annotations

import json
import re
import secrets
from pathlib import Path

from . import config, db, paths
from .hub import Hub

BASES = ("low", "mid", "high")
CLASSES = tuple(b + r for b in BASES for r in ("", "!"))
ROWS = ("low", "mid", "high", "risk")
CLASS_TEXT = {"low": "simple", "mid": "medium", "high": "hard", "risk": "risky"}
REVIEWS = ("phase_end", "now", "none")
_MODEL_STRENGTH = {"haiku": 0.0, "sonnet": 1.0, "opus": 2.0, "fable": 3.5}
_EFFORT_SHIFT = {None: 0.0, "low": -0.25, "medium": 0.0, "high": 0.4, "xhigh": 1.0, "max": 1.2}
TICKET_RE = re.compile(r"TF-TICKET:\s*([a-f0-9]{10})")
ROLE_AGENT = {"executor": "tf-executor", "reviewer": "tf-reviewer", "final_reviewer": "tf-reviewer", "critic": "tf-critic",
              "architect": "tf-architect", "arbiter": "tf-arbiter", "summarizer": "tf-summarizer", "analyst": "tf-analyst",
              "scout": "tf-scout", "researcher": "tf-researcher", "observer": "tf-observer"}


def cls_of(complexity: int, risk: bool | int) -> str:
    base = "low" if complexity <= 2 else "mid" if complexity == 3 else "high"
    return base + ("!" if risk else "")


def row_of(cls: str) -> str:
    return "risk" if cls.endswith("!") else cls


def strength(slot: dict) -> float:
    shift = _EFFORT_SHIFT.get(slot.get("effort"), 0.0)
    return _MODEL_STRENGTH[slot["model"]] + shift * (1.0 if slot["model"] in ("opus", "fable") else 0.4)


# ---------- the table ----------
def project_table_file(root: str | Path) -> Path:
    return paths.project_dir(Path(root)) / "routing.json"


def check_row(name: str, row: dict) -> dict:
    if name not in ROWS:
        raise config.ConfigError(f"There is no class \"{name}\". Available: {', '.join(ROWS)}")
    model, effort, review = row.get("model"), row.get("effort") or None, row.get("review") or "phase_end"
    if model not in config.MODELS:
        raise config.ConfigError(f"{name}: the model must be one of {', '.join(config.MODELS)}")
    if model == "haiku":
        raise config.ConfigError(f"{name}: Haiku writes no code — an executor needs at least sonnet")
    if effort not in (None, *config.EFFORTS):
        raise config.ConfigError(f"{name}: effort must be one of {', '.join(config.EFFORTS)}")
    if review not in REVIEWS:
        raise config.ConfigError(f"{name}: review must be one of {', '.join(REVIEWS)}")
    if name == "risk" and review != "now":
        raise config.ConfigError("risk: risky work is reviewed at once (review=now) whatever the model")
    return {"model": model, "effort": effort, "review": review}


def table(root: str | Path | None = None, cfg: dict | None = None) -> dict:
    """The table in force for a project: shared defaults, overridden row by row by the project's file."""
    cfg = cfg or config.load()
    out = {k: dict(v) for k, v in cfg["routing"]["table"].items()}
    if root:
        f = project_table_file(root)
        try:
            own = json.loads(f.read_text(encoding="utf-8")).get("table") or {}
        except (OSError, ValueError, AttributeError):
            own = {}
        for k, v in own.items():
            if k in ROWS and isinstance(v, dict):
                try:
                    out[k] = check_row(k, {**out.get(k, {}), **v})
                except config.ConfigError:
                    pass                            # a broken row in the project file: keep the default
    return out


def set_project_row(root: str | Path, name: str, row: dict, reason: str) -> dict:
    """Change one row of the project's own table (tf_route action=set_class, or the owner in the panel)."""
    f = project_table_file(root)
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    cur = table(root)
    data.setdefault("table", {})[name] = check_row(name, {**cur.get(name, {}), **{k: v for k, v in row.items() if v is not None}})
    data.setdefault("why", []).append(f"{db.now():.0f} {name}: {reason}"[:300])
    data["why"] = data["why"][-20:]
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(f)
    return table(root)


def ladder(cfg: dict | None = None) -> list[dict]:
    """The escalation ladder of the executor, weakest first. Haiku never writes code."""
    lad = [s for s in config.profile(cfg)["ladder"] if s.get("model") != "haiku"]
    return lad or [{"model": "sonnet", "effort": "medium"}, {"model": "opus", "effort": "high"}]


class Router:
    def __init__(self, hub: Hub | None = None, cfg: dict | None = None):
        self.hub = hub or Hub()
        self.con = self.hub.con
        self.cfg = cfg or config.load()

    def _root(self, project_id: str | None) -> Path | None:
        p = self.hub.project(project_id) if project_id else None
        return Path(p["path"]) if p else None

    # ---------- statistics: shown, never acted on ----------
    def stats(self) -> dict:
        """{(cls, slot): {n, ok, cost}} over closed executor tickets, all projects."""
        out: dict = {}
        for r in db.rows(self.con, "SELECT cls, slot, status, cost FROM ticket WHERE role='executor' "
                                   "AND status IN('pass','fail','late_fail')"):
            s = out.setdefault((r["cls"], r["slot"]), {"n": 0, "ok": 0, "cost_sum": 0.0, "cost_n": 0})
            s["n"] += 1
            s["ok"] += r["status"] == "pass"
            if r["cost"] > 0:
                s["cost_sum"] += r["cost"]
                s["cost_n"] += 1
        return out

    # ---------- tickets ----------
    def dispatch(self, project_id: str, role: str = "executor", task_id: int | None = None,
                 step: dict | None = None) -> dict:
        """Decide the model for one agent call and issue a ticket for it."""
        prof = config.profile(self.cfg)
        if role != "executor":
            if role not in prof["roles"]:
                raise ValueError(f"There is no role \"{role}\". Available: executor, {', '.join(prof['roles'])}")
            slot = prof["roles"][role]
            return self._issue(project_id, role, slot, task_id, step, cls="", rung=-1,
                               reason=f"role {role} by the profile \"{self.cfg['profile']}\"", review="none")
        if not step:
            raise ValueError("An executor needs a plan step (step)")
        cls = cls_of(step["complexity"], step["risk"])
        rows = table(self._root(project_id), self.cfg)
        row = rows[row_of(cls)]
        lad = ladder(self.cfg)
        prev = db.rows(self.con, "SELECT rung, slot, status FROM ticket WHERE project_id=? AND step_id=? "
                                 "AND role='executor' AND status IN('fail','late_fail') ORDER BY ts",
                       (project_id, step["id"]))
        start = {"model": row["model"], "effort": row["effort"]}
        if not prev:
            slot = start
            rung = next((i for i, s in enumerate(lad) if strength(s) >= strength(start) - 1e-9), len(lad) - 1)
            reason = f"class \"{CLASS_TEXT[row_of(cls)]}\" by the project table → {config.slot_key(start)}"
        else:
            rung = max(p["rung"] for p in prev) + 1
            if rung >= len(lad):
                return {"escalate": True, "reason": "The whole ladder is used up. Hand the step to the architect "
                        "(tf_dispatch role=architect) or ask the owner a question (tf_inbox action=ask) and take another step."}
            slot = lad[rung]
            if strength(slot) < strength(start):
                slot = start
            reason = f"failure #{len(prev)} → one rung up: {config.slot_key(slot)}"
        review = "now" if step["risk"] else row["review"]
        return self._issue(project_id, "executor", slot, task_id, step, cls=cls, rung=rung, reason=reason, review=review)

    def _issue(self, project_id, role, slot, task_id, step, cls, rung, reason, review) -> dict:
        tid = secrets.token_hex(5)
        self.con.execute(
            "INSERT INTO ticket(id,ts,project_id,task_id,step_id,role,cls,kind,rung,model,effort,slot) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (tid, db.now(), project_id, task_id, step["id"] if step else None, role, cls,
             (step or {}).get("kind", ""), rung, slot["model"], slot.get("effort"), config.slot_key(slot)))
        self.hub.event(project_id, "agent.planned", {"ticket": tid, "role": role, "model": config.slot_key(slot),
                                                     "step": (step or {}).get("label"), "reason": reason})
        return {"ticket": tid, "role": role, "model": slot["model"], "effort": slot.get("effort"),
                "rung": rung, "class": cls, "reason": reason, "review": review}

    def ticket(self, tid: str) -> dict | None:
        return db.row(self.con, "SELECT * FROM ticket WHERE id=?", (tid,))

    def close(self, tid: str, outcome: str, note: str = "") -> dict:
        if outcome not in ("pass", "fail", "cancelled"):
            raise ValueError("outcome: pass, fail or cancelled")
        t = self.ticket(tid)
        if not t:
            raise ValueError(f"Ticket {tid} does not exist")
        self.con.execute("UPDATE ticket SET status=?, note=?, closed=? WHERE id=?", (outcome, note[:500], db.now(), tid))
        self.hub.event(t["project_id"], "agent.result", {"ticket": tid, "role": t["role"], "model": t["slot"],
                                                         "outcome": outcome, "note": note[:200]})
        return self.ticket(tid)

    def blame(self, project_id: str, step_id: int, note: str = "") -> dict | None:
        """A bug found later in a step that had passed: count it against the model that did it."""
        t = db.row(self.con, "SELECT * FROM ticket WHERE project_id=? AND step_id=? AND role='executor' "
                             "AND status='pass' ORDER BY ts DESC LIMIT 1", (project_id, step_id))
        if not t:
            return None
        self.con.execute("UPDATE ticket SET status='late_fail', note=? WHERE id=?",
                         ((t["note"] + " | defect found later: " + note)[:500], t["id"]))
        self.hub.event(project_id, "agent.blamed", {"ticket": t["id"], "model": t["slot"], "note": note[:200]})
        return self.ticket(t["id"])

    def verify_call(self, prompt: str, model: str | None, effort: str | None, sub: str | None = None) -> str | None:
        """For the PreToolUse hook: None if the agent call matches its ticket, else what to fix."""
        m = TICKET_RE.search(prompt or "")
        if not m:
            return None
        t = self.ticket(m.group(1))
        if not t:
            return f"Ticket {m.group(1)} not found — get a new one via tf_dispatch."
        if t["status"] != "open":
            return f"Ticket {t['id']} is already closed ({t['status']}) — get a new one via tf_dispatch."
        if t["agent_id"]:
            return (f"An agent is already launched on ticket {t['id']} ({t['agent_id'][:10]}). One ticket — one launch: "
                    "wait for its report or close the ticket (tf_result) and get a new one.")
        want_agent = ROLE_AGENT.get(t["role"], "")
        if sub is not None and want_agent and want_agent not in (sub or ""):
            return f"Ticket {t['id']} was issued for the role {t['role']}: pass subagent_type=\"taskflow:{want_agent}\" to Agent."
        want = []
        if (model or "") != t["model"]:
            want.append(f'model="{t["model"]}"')
        if t["effort"] and (effort or "") != t["effort"]:
            want.append(f'effort="{t["effort"]}"')
        if want:
            return (f"The call does not match ticket {t['id']}: pass {', '.join(want)} to Agent "
                    f"(role {t['role']}). The project table picks the model, do not change it silently; "
                    f"if you disagree — tf_route action=set_class with a reason.")
        return None

    # ---------- digest for the owner, the analyst and the dashboard ----------
    def policy(self, project_id: str | None = None) -> dict:
        rows = table(self._root(project_id), self.cfg)
        return {k: config.slot_key(v) + f" · review {'at once' if v['review'] == 'now' else 'at the end of the phase' if v['review'] == 'phase_end' else 'none'}"
                for k, v in rows.items()}

    def summary(self, project_id: str | None = None) -> dict:
        """Numbers for the monitoring tab: per class and model, escalations, waste."""
        where, args = ("WHERE project_id=?", (project_id,)) if project_id else ("", ())
        tickets = db.rows(self.con, f"SELECT * FROM ticket {where} ORDER BY ts", args)
        ex = [t for t in tickets if t["role"] == "executor" and t["status"] in ("pass", "fail", "late_fail")]
        cells: dict = {}
        for t in ex:
            c = cells.setdefault((t["cls"], t["slot"]), {"class": t["cls"], "model": t["slot"], "n": 0, "ok": 0, "cost": 0.0})
            c["n"] += 1
            c["ok"] += t["status"] == "pass"
            c["cost"] += t["cost"]
        steps: dict = {}
        for t in ex:
            steps.setdefault((t["project_id"], t["step_id"]), []).append(t)
        chains = sum(1 for ts in steps.values() if len(ts) > 1)
        wasted = sum(t["cost"] for t in ex if t["status"] != "pass")
        total = sum(t["cost"] for t in tickets)
        roles: dict = {}
        for t in tickets:
            r = roles.setdefault(t["role"], {"role": t["role"], "calls": 0, "cost": 0.0})
            r["calls"] += 1
            r["cost"] += t["cost"]
        return {"tickets": len(tickets), "executor_attempts": len(ex), "steps": len(steps),
                "escalated_steps": chains, "wasted_cost": wasted, "total_cost": total, "saved_vs_strong": 0.0,
                "cells": sorted(cells.values(), key=lambda c: (c["class"], c["model"])),
                "roles": sorted(roles.values(), key=lambda r: -r["cost"]), "policy": self.policy(project_id)}

    def analysis_due(self) -> dict:
        """Kept for the panel: the analyst runs only when the owner asks (the table never changes by itself)."""
        return {"due": False, "new_outcomes": 0, "work_min": 0}

    def mark_analysed(self) -> None:
        closed = db.row(self.con, "SELECT COUNT(*) c FROM ticket WHERE status IN('pass','fail','late_fail')")["c"]
        self.hub.put("analysis", {"ts": db.now(), "tickets": closed})

    def digest(self, project_id: str | None = None) -> str:
        """A short text for the analyst agent: facts only, a couple of thousand tokens at most."""
        s = self.summary(project_id)
        L = [f"Tickets in all {s['tickets']}, executor attempts {s['executor_attempts']} on {s['steps']} steps; "
             f"steps with escalation {s['escalated_steps']}.",
             f"Wasted (failures): {round(s['wasted_cost'] / 1000)}k of {round(s['total_cost'] / 1000)}k weighted tokens.",
             "", "class | model | attempts | first-try success | avg cost, k"]
        for c in s["cells"]:
            L.append(f"{c['class']} | {c['model']} | {c['n']} | {round(100 * c['ok'] / c['n'])}% | {round(c['cost'] / c['n'] / 1000)}")
        L += ["", "Model table: " + "; ".join(f"{k} → {v}" for k, v in s["policy"].items())]
        bad = db.rows(self.con, "SELECT cls, slot, kind, note FROM ticket WHERE role='executor' AND status IN('fail','late_fail') "
                                "ORDER BY ts DESC LIMIT 10")
        if bad:
            L += ["", "Latest failures:"] + [f"- {b['cls']}/{b['slot']}/{b['kind']}: {b['note'][:140]}" for b in bad]
        return "\n".join(L)
