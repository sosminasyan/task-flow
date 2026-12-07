"""Spending as the chats themselves recorded it: ~/.claude/projects/<project>/**/*.jsonl.

2.0 summed the plugin's own usage table, which saw only part of the work and showed odd figures. Here every
assistant reply of the project's chats and of their subagents is read straight from the transcripts, each API
message counted once (one message is written as several lines sharing `message.id`), and grouped by day, model
and role (orchestrator = the main chat; a subagent's role comes from its .meta.json). The files are read once and
then only their new tail; the sums are kept in ~/.taskflow/ledger.json.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
from pathlib import Path

from . import config, paths

ROLE_OF_AGENT = {"tf-executor": "executor", "tf-reviewer": "reviewer", "tf-critic": "critic", "tf-architect": "architect",
                 "tf-arbiter": "arbiter", "tf-summarizer": "summarizer", "tf-analyst": "analyst", "tf-scout": "scout",
                 "tf-researcher": "researcher", "tf-observer": "observer"}
FIELDS = ("calls", "t_in", "t_cw", "t_cr", "t_out")


def projects_root() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude")) / "projects"


def slug(path: str | Path) -> str:
    """How Claude Code names a project's transcript folder: every character that is not a letter or digit becomes "-"."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(Path(path)))


def folders(project_path: str | Path) -> list[Path]:
    base, s = projects_root(), slug(project_path)
    if not base.is_dir():
        return []
    return [d for d in base.iterdir() if d.is_dir() and (d.name.lower() == s.lower() or d.name.lower().startswith(s.lower() + "--claude-worktrees-"))]


def _role(f: Path) -> str:
    if f.parent.name != "subagents":
        return "orchestrator"
    meta = f.with_name(f.name[:-len(".jsonl")] + ".meta.json")
    try:
        t = str(json.loads(meta.read_text(encoding="utf-8")).get("agentType") or "")
    except (OSError, ValueError):
        return "subagent"
    t = t.split(":")[-1]
    return ROLE_OF_AGENT.get(t, t or "subagent")


def _model(m: str) -> str:
    m = (m or "").lower()
    for a in config.MODELS:
        if a in m:
            return a
    return m or "?"


def _parse(f: Path, offset: int, seen: set) -> tuple[dict, int]:
    rows: dict = {}
    try:
        with f.open("rb") as h:
            h.seek(offset)
            data = h.read()
    except OSError:
        return rows, offset
    end = data.rfind(b"\n")
    if end < 0:
        return rows, offset
    role = _role(f)
    for raw in data[:end].split(b"\n"):
        if b'"usage"' not in raw or b'"assistant"' not in raw:
            continue
        try:
            o = json.loads(raw)
        except ValueError:
            continue
        msg = o.get("message") if isinstance(o, dict) else None
        if not isinstance(msg, dict) or o.get("type") != "assistant" or not isinstance(msg.get("usage"), dict):
            continue
        model = str(msg.get("model") or "")
        if model.startswith("<"):
            continue
        mid = msg.get("id") or o.get("uuid")
        if not mid or mid in seen:
            continue
        seen.add(mid)
        u = msg["usage"]
        try:
            day = _dt.datetime.fromisoformat(str(o.get("timestamp") or "").replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d")
        except ValueError:
            day = "?"
        k = f"{day}|{_model(model)}|{role}"
        r = rows.setdefault(k, [0, 0, 0, 0, 0])
        r[0] += 1
        r[1] += int(u.get("input_tokens") or 0)
        r[2] += int(u.get("cache_creation_input_tokens") or 0)
        r[3] += int(u.get("cache_read_input_tokens") or 0)
        r[4] += int(u.get("output_tokens") or 0)
    return rows, offset + end + 1


def _cache_file() -> Path:
    return paths.home() / "ledger.json"


def collect(project_path: str | Path) -> dict:
    """{"rows": {"day|model|role": [calls, in, cache_write, cache_read, out]}, "files": n} for one project, refreshed."""
    cf = _cache_file()
    try:
        cache = json.loads(cf.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}
    key = slug(project_path).lower()
    pc = cache.get(key) or {"files": {}, "ids": []}
    seen = set(pc.get("ids") or [])
    changed = False
    for d in folders(project_path):
        for f in list(d.glob("*.jsonl")) + list(d.glob("*/subagents/*.jsonl")):
            try:
                st = f.stat()
            except OSError:
                continue
            name = str(f)
            fc = pc["files"].get(name) or {"size": 0, "offset": 0, "rows": {}}
            if st.st_size == fc["size"]:
                continue
            off = fc["offset"] if st.st_size > fc["size"] else 0
            if off == 0:
                fc["rows"] = {}
            rows, off = _parse(f, off, seen)
            for k, v in rows.items():
                cur = fc["rows"].setdefault(k, [0, 0, 0, 0, 0])
                for i in range(5):
                    cur[i] += v[i]
            fc.update(size=st.st_size, offset=off)
            pc["files"][name] = fc
            changed = True
    if changed:
        pc["ids"] = list(seen)[-200000:]
        cache[key] = pc
        try:
            tmp = cf.with_suffix(".tmp")
            tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
            tmp.replace(cf)
        except OSError:
            pass
    total: dict = {}
    for fc in pc["files"].values():
        for k, v in fc["rows"].items():
            cur = total.setdefault(k, [0, 0, 0, 0, 0])
            for i in range(5):
                cur[i] += v[i]
    return {"rows": total, "files": len(pc["files"])}


def weighted(cfg: dict, model: str, v: list[int]) -> float:
    """The same weighted tokens the plugin calibrates against the app's weekly percentage."""
    w, tw = cfg["weights"].get(model, 0.0), cfg["token_weights"]
    return w * (v[1] * tw["input"] + v[2] * tw["cache_write"] + v[3] * tw["cache_read"] + v[4] * tw["output"])


def summary(project_path: str | Path, factor: float | None, days: int = 7, cfg: dict | None = None) -> dict:
    """What the Usage tab shows: shares by model and role, the orchestrator's share, per day; % of the week when known."""
    cfg = cfg or config.load()
    rows = collect(project_path)["rows"]
    since = (_dt.date.today() - _dt.timedelta(days=days - 1)).isoformat()
    by_model: dict = {}
    by_role: dict = {}
    by_day: dict = {}
    total_w = total_out = 0.0
    for k, v in rows.items():
        day, model, role = k.split("|")
        if day < since:
            continue
        wv = weighted(cfg, model, v)
        total_w += wv
        total_out += v[4]
        for bucket, name in ((by_model, model), (by_role, role), (by_day, day)):
            b = bucket.setdefault(name, {"key": name, "calls": 0, "output": 0, "weighted": 0.0})
            b["calls"] += v[0]
            b["output"] += v[4]
            b["weighted"] += wv

    def fin(bucket: dict) -> list[dict]:
        out = []
        for b in sorted(bucket.values(), key=lambda x: -x["weighted"]):
            b["share"] = round(100 * b["weighted"] / total_w, 1) if total_w else None
            b["percent"] = round(b["weighted"] * factor, 2) if factor else None
            b["weighted"] = round(b["weighted"])
            out.append(b)
        return out

    roles = fin(by_role)
    orch = next((r["share"] for r in roles if r["key"] == "orchestrator"), 0.0 if total_w else None)
    return {"source": "chat transcripts (~/.claude/projects), every model reply counted once", "days": days,
            "by_model": fin(by_model), "by_role": roles, "by_day": sorted(fin(by_day), key=lambda x: x["key"]),
            "orchestrator_share": orch, "total": {"weighted": round(total_w), "output": int(total_out),
                                                   "percent": round(total_w * factor, 2) if factor else None},
            "percent_note": "estimate from the weekly counter calibration" if factor else "no data: the weekly percent is not calibrated yet"}
