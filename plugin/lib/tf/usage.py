"""Where the limits go: tokens per project, task, role and model, shown as a share of the weekly limit.

The real weekly percentage comes from the app (mod or status line) as samples.
Per-task figures are estimates: weighted tokens times a factor calibrated from
how much the real percentage moved while those tokens were spent.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import config, db
from .hub import Hub


def alias(model_id: str | None) -> str:
    m = (model_id or "").lower()
    for a in config.MODELS:
        if a in m:
            return a
    return "opus" if not m or m.startswith("claude") else m.split("/")[-1].split("-")[0]


def cost_of(cfg: dict, model: str, t_in: int = 0, t_out: int = 0, t_cr: int = 0, t_cw: int = 0) -> float:
    """Weighted tokens: how heavily this usage presses on the subscription limit."""
    w, tw = cfg["weights"].get(alias(model), 0.0), cfg["token_weights"]   # non-Claude models do not touch the limit
    return w * (t_in * tw["input"] + t_out * tw["output"] + t_cr * tw["cache_read"] + t_cw * tw["cache_write"])


# ---------- transcripts (internal format: read tolerantly, never fail the caller) ----------
def parse_transcript(path: str | Path, offset: int = 0, sidechains: bool = False) -> tuple[list[dict], int]:
    """Usage of assistant messages after byte `offset`. Returns (rows, new_offset).
    One row per API message (lines of one message share an id and are merged)."""
    p = Path(path)
    try:
        size = p.stat().st_size
        if offset > size:
            offset = 0
        with p.open("rb") as f:
            f.seek(offset)
            data = f.read()
    except OSError:
        return [], offset
    end = data.rfind(b"\n")
    if end < 0:
        return [], offset
    msgs: dict[str, dict] = {}
    for raw in data[:end].split(b"\n"):
        if b'"usage"' not in raw:
            continue
        try:
            o = json.loads(raw)
        except ValueError:
            continue
        msg = o.get("message") if isinstance(o, dict) else None
        if not isinstance(msg, dict) or o.get("type") != "assistant":
            continue
        if o.get("isSidechain") and not sidechains:
            continue
        u = msg.get("usage")
        if not isinstance(u, dict):
            continue
        row = {"model": msg.get("model") or "", "t_in": int(u.get("input_tokens") or 0),
               "t_out": int(u.get("output_tokens") or 0), "t_cr": int(u.get("cache_read_input_tokens") or 0),
               "t_cw": int(u.get("cache_creation_input_tokens") or 0)}
        if row["model"].startswith("<"):       # synthetic rows carry no real usage
            continue
        key = msg.get("id") or o.get("uuid") or str(len(msgs))
        old = msgs.get(key)
        if not old or row["t_out"] >= old["t_out"]:
            msgs[key] = row
    return list(msgs.values()), offset + end + 1


def context_tokens(path: str | Path, tail_bytes: int = 400_000) -> int | None:
    """Size of the conversation as the last main-thread request saw it."""
    p = Path(path)
    try:
        size = p.stat().st_size
        rows, _ = parse_transcript(p, max(0, size - tail_bytes))
    except OSError:
        return None
    if not rows:
        return None
    last = rows[-1]
    return last["t_in"] + last["t_cr"] + last["t_cw"]


def subagent_transcript(session_transcript: str | Path, agent_id: str) -> Path | None:
    base = Path(session_transcript)
    d = base.with_suffix("") / "subagents"
    for cand in (d / f"agent-{agent_id}.jsonl", d / f"{agent_id}.jsonl"):
        if cand.exists():
            return cand
    return None


class Usage:
    def __init__(self, hub: Hub | None = None, cfg: dict | None = None):
        self.hub = hub or Hub()
        self.con = self.hub.con
        self.cfg = cfg or config.load()

    def record(self, project_id: str | None, model: str, t_in=0, t_out=0, t_cr=0, t_cw=0, session_id: str = "",
               task_id: int | None = None, role: str = "", ticket_id: str = "", source: str = "") -> float:
        cost = cost_of(self.cfg, model, t_in, t_out, t_cr, t_cw)
        self.con.execute(
            "INSERT INTO usage(ts,project_id,session_id,task_id,role,model,ticket_id,t_in,t_out,t_cr,t_cw,cost,source)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (db.now(), project_id, session_id, task_id, role, alias(model), ticket_id, t_in, t_out, t_cr, t_cw, cost, source))
        return cost

    def record_rows(self, rows: list[dict], **kw) -> float:
        """Sum transcript rows per model and store one usage row for each."""
        by: dict[str, dict] = {}
        for r in rows:
            a = by.setdefault(alias(r["model"]), {"t_in": 0, "t_out": 0, "t_cr": 0, "t_cw": 0})
            for k in a:
                a[k] += r[k]
        return sum(self.record(model=m, **t, **kw) for m, t in by.items())

    def collect_session(self, session_id: str, task_id: int | None = None) -> float:
        """Account the orchestrator's own tokens written to the session transcript since last time."""
        s = self.hub.session(session_id)
        if not s or not s["transcript"]:
            return 0.0
        rows, off = parse_transcript(s["transcript"], s["tr_offset"] or 0)
        self.con.execute("UPDATE session SET tr_offset=? WHERE id=?", (off, session_id))
        if not rows:
            return 0.0
        return self.record_rows(rows, project_id=s["project_id"], session_id=session_id, task_id=task_id,
                                role="orchestrator", source="transcript")

    def collect_agent(self, ticket: dict, session_id: str, agent_id: str = "", response: dict | None = None) -> float:
        """Account one finished subagent against its ticket: its transcript if readable, else the tool's own totals."""
        s = self.hub.session(session_id) or {}
        rows: list[dict] = []
        if agent_id and s.get("transcript"):
            f = subagent_transcript(s["transcript"], agent_id)
            if f:
                rows, _ = parse_transcript(f, 0, sidechains=True)
        kw = dict(project_id=ticket["project_id"], session_id=session_id, task_id=ticket["task_id"],
                  role=ticket["role"], ticket_id=ticket["id"])
        if rows:
            self.hub.put(f"calls:{ticket['id']}", len(rows))            # model calls of this run, for the Agents tab
            cost = self.record_rows(rows, source="subagent-transcript", **kw)
            tokens = sum(r["t_in"] + r["t_out"] + r["t_cr"] + r["t_cw"] for r in rows)
        else:
            u = (response or {}).get("usage") or {}
            t_in, t_out = int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0)
            t_cr, t_cw = int(u.get("cache_read_input_tokens") or 0), int(u.get("cache_creation_input_tokens") or 0)
            if not (t_in or t_out or t_cr or t_cw):
                t_in = int((response or {}).get("totalTokens") or 0)
            cost = self.record(model=ticket["model"], t_in=t_in, t_out=t_out, t_cr=t_cr, t_cw=t_cw,
                               source="tool-response", **kw)
            tokens = t_in + t_out + t_cr + t_cw
        dur = float((response or {}).get("totalDurationMs") or 0) / 1000
        self.con.execute("UPDATE ticket SET cost=cost+?, tokens=tokens+?, duration=duration+?, agent_id=? WHERE id=?",
                         (cost, tokens, dur, agent_id, ticket["id"]))
        return cost

    # ---------- real limits ----------
    def record_limits(self, samples: list[dict]) -> None:
        """`samples`: [{kind: five_hour|seven_day, percent, resets_at}] as the app reports them."""
        for s in samples:
            kind, pct = s.get("kind"), s.get("percent")
            if kind not in ("five_hour", "seven_day") or pct is None:
                continue
            last = db.row(self.con, "SELECT ts, percent FROM limit_sample WHERE kind=? ORDER BY ts DESC LIMIT 1", (kind,))
            if last and abs(last["percent"] - pct) < 0.05 and db.now() - last["ts"] < 600:
                continue
            self.con.execute("INSERT INTO limit_sample(ts,kind,percent,resets_at) VALUES(?,?,?,?)",
                             (db.now(), kind, float(pct), str(s.get("resets_at") or "")))

    def limits(self) -> dict:
        out = {}
        for kind in ("five_hour", "seven_day"):
            last = db.row(self.con, "SELECT * FROM limit_sample WHERE kind=? ORDER BY ts DESC LIMIT 1", (kind,))
            if not last:
                continue
            then = db.row(self.con, "SELECT * FROM limit_sample WHERE kind=? AND ts<=? ORDER BY ts DESC LIMIT 1",
                          (kind, last["ts"] - 3600)) or db.row(
                self.con, "SELECT * FROM limit_sample WHERE kind=? ORDER BY ts LIMIT 1", (kind,))
            hours = (last["ts"] - then["ts"]) / 3600
            rate = (last["percent"] - then["percent"]) / hours if hours > 0.2 and last["percent"] >= then["percent"] else 0
            out[kind] = {"percent": last["percent"], "resets_at": last["resets_at"], "age_min": round((db.now() - last["ts"]) / 60),
                         "per_hour": round(rate, 2),
                         "hours_left": round((100 - last["percent"]) / rate, 1) if rate > 0.05 else None}
        return out

    def percent_per_unit(self) -> float | None:
        """Share of the weekly limit one weighted token takes, learned from the last two weeks."""
        samples = db.rows(self.con, "SELECT ts, percent FROM limit_sample WHERE kind='seven_day' AND ts>? ORDER BY ts",
                          (db.now() - 14 * 86400,))
        d_pct = d_cost = 0.0
        for a, b in zip(samples, samples[1:]):
            if b["percent"] < a["percent"] or b["ts"] - a["ts"] > 6 * 3600:
                continue                                   # the window reset, or nobody was watching
            c = db.row(self.con, "SELECT COALESCE(SUM(cost),0) c FROM usage WHERE ts>? AND ts<=?", (a["ts"], b["ts"]))["c"]
            if c > 0:
                d_pct += b["percent"] - a["percent"]
                d_cost += c
        if d_cost <= 0 or d_pct <= 0:
            return None
        return d_pct / d_cost

    # ---------- reports ----------
    def breakdown(self, project_id: str | None = None, since: float = 0) -> dict:
        """Everything the monitoring tab shows about spending. Percentages are estimates."""
        f = self.percent_per_unit()
        where, args = "WHERE ts>=?", [since]
        if project_id:
            where += " AND project_id=?"
            args.append(project_id)

        def pct(cost: float):
            return round(cost * f, 2) if f else None

        def group(col: str) -> list[dict]:
            rs = db.rows(self.con, f"SELECT {col} k, SUM(cost) cost, SUM(t_in) t_in, SUM(t_out) t_out, SUM(t_cr) t_cr, "
                                   f"SUM(t_cw) t_cw, COUNT(*) n FROM usage {where} GROUP BY {col} ORDER BY cost DESC", args)
            return [{"key": r["k"], "cost": round(r["cost"]), "percent": pct(r["cost"]), "input": r["t_in"] + r["t_cr"] + r["t_cw"],
                     "output": r["t_out"], "rows": r["n"]} for r in rs]

        total = db.row(self.con, f"SELECT COALESCE(SUM(cost),0) c, COALESCE(SUM(t_in+t_cr+t_cw),0) i, COALESCE(SUM(t_out),0) o "
                                 f"FROM usage {where}", args)
        return {"calibrated": f is not None, "total": {"cost": round(total["c"]), "percent": pct(total["c"]),
                                                       "input": total["i"], "output": total["o"]},
                "by_role": group("role"), "by_model": group("model"), "by_task": group("task_id"),
                "by_project": group("project_id") if not project_id else [], "limits": self.limits()}

    def task_percent(self, project_id: str, task_id: int) -> float | None:
        f = self.percent_per_unit()
        c = db.row(self.con, "SELECT COALESCE(SUM(cost),0) c FROM usage WHERE project_id=? AND task_id=?",
                   (project_id, task_id))["c"]
        return round(c * f, 2) if f else None


# ---------- context: when is it time for a fresh chat ----------
class Context:
    """How full the chat is against a fixed mark (a rule: 600 000 tokens).

    The mark never stops the work and never asks for a new chat: green below 80 % of it,
    yellow up to it, red past it — and red means only "remind the owner in the reports".
    """

    def __init__(self, hub: Hub | None = None, cfg: dict | None = None):
        self.hub = hub or Hub()
        self.con = self.hub.con
        self.cfg = (cfg or config.load())["context"]

    def limit(self) -> int:
        return max(1, int(self.cfg.get("limit") or 600000))

    def state(self, project_id: str, session_id: str, tokens: int, window: int | None = None) -> dict:
        limit = self.limit()
        warn = int(limit * float(self.cfg.get("warn_share") or 0.8))
        level = "red" if tokens >= limit else "yellow" if tokens >= warn else "green"
        return {"tokens": tokens, "threshold": limit, "limit": limit, "window": int(window or 0), "level": level,
                "fill": round(min(1.0, tokens / limit), 3), "floor": 0, "bloated": False}

    def sample(self, project_id: str, session_id: str, tokens: int, window: int | None = None) -> dict:
        s = self.hub.session(session_id)
        age = db.now() - s["started"] if s else 0
        self.con.execute("INSERT INTO context_sample(ts,project_id,session_id,tokens,age) VALUES(?,?,?,?,?)",
                         (db.now(), project_id, session_id, int(tokens), age))
        st = self.state(project_id, session_id, int(tokens), window)
        key = f"ctx_level:{session_id}"
        prev = self.hub.get(key)
        st["changed"] = prev != st["level"]
        if st["changed"]:
            self.hub.put(key, st["level"])
            if st["level"] == "red":
                self.hub.event(project_id, "context.red", {"session": session_id, "tokens": tokens, "threshold": st["threshold"]})
        # past the mark the reminder repeats, but not on every tool call
        st["remind"] = False
        if st["level"] == "red":
            rkey = f"ctx_remind:{session_id}"
            last = float(self.hub.get(rkey, 0) or 0)
            if st["changed"] or db.now() - last >= 60 * float(self.cfg.get("remind_min") or 45):
                self.hub.put(rkey, db.now())
                st["remind"] = True
        return st
