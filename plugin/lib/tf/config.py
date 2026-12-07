"""Settings: which model plays which role, the escalation ladder, weights, thresholds.

Defaults live here; the user's file ~/.taskflow/config.json holds only what differs.
The mod, the dispatcher and the model (through tf_route) all change it via `update()`.
"""
from __future__ import annotations

import copy
import json

from . import paths

MODELS = ("haiku", "sonnet", "opus", "fable")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
ROLES = {
    "architect": "Architect: a new project, hard decisions, the Spec mode",
    "arbiter": "Arbiter: disputes between agents, a question unanswered for 30 minutes",
    "critic": "Cold critic of the approach",
    "reviewer": "Reviewer: checks the work of cheaper models at the end of a phase",
    "final_reviewer": "Broad review at the end of a complex task",
    "summarizer": "Summarizer of long messages",
    "analyst": "Routing analyst (about once per hour of work)",
    "scout": "Scout: wide search through the code",
    "researcher": "Researcher: web search, a digest with sources",
    "observer": "Observer: launched only when the watch script raised a flag (at most once per 30 minutes)",
}


def _r(model: str, effort: str | None = None) -> dict:
    return {"model": model, "effort": effort}


PROFILES = {
    # Max subscription: the strongest models where thinking matters, cheap ones for hands.
    "max": {
        "title": "Max — maximum quality",
        "orchestrator": _r("opus", "high"),
        "roles": {
            # Fable only for the architect: it is called rarely — architecture choice, a new project,
            # the final spec, a step the whole ladder failed. Everything else stays on Sonnet/Opus.
            "architect": _r("fable", "xhigh"), "arbiter": _r("opus", "high"),
            "critic": _r("opus", "high"), "reviewer": _r("opus", "medium"),
            "final_reviewer": _r("opus", "high"), "summarizer": _r("sonnet", "medium"),
            "analyst": _r("sonnet", "medium"), "scout": _r("haiku"),
            "researcher": _r("sonnet", "medium"), "observer": _r("sonnet", "medium"),
        },
        # escalation ladder of the executor after a failure (the start is the table below); Haiku writes no code
        "ladder": [_r("sonnet", "medium"), _r("opus", "medium"), _r("opus", "high"), _r("opus", "xhigh")],
    },
    # Smaller plans: no Fable, Opus only where nothing else will do.
    "economy": {
        "title": "Economy — without a Max subscription",
        "orchestrator": _r("sonnet", "high"),
        "roles": {
            "architect": _r("opus", "xhigh"), "arbiter": _r("opus", "high"),
            "critic": _r("opus", "medium"), "reviewer": _r("sonnet", "high"),
            "final_reviewer": _r("opus", "medium"), "summarizer": _r("sonnet", "medium"),
            "analyst": _r("sonnet", "high"), "scout": _r("haiku"),
            "researcher": _r("sonnet", "medium"), "observer": _r("sonnet", "medium"),
        },
        "ladder": [_r("sonnet", "medium"), _r("opus", "medium"), _r("opus", "high")],
    },
}

DEFAULTS = {
    "profile": "max",
    "profiles": PROFILES,
    # Relative price of a token against the subscription limit (haiku input = 1).
    "weights": {"haiku": 1.0, "sonnet": 3.0, "opus": 5.0, "fable": 10.0},
    "token_weights": {"input": 1.0, "output": 5.0, "cache_read": 0.1, "cache_write": 1.25},
    "effort_cost": {"low": 0.7, "medium": 1.0, "high": 1.3, "xhigh": 1.7, "max": 2.2},
    # 2.1: a plain table "class of work -> model, effort, review" instead of a self-learning formula.
    # These are only defaults: a project overrides rows in its own .project/routing.json (tf_route action=set_class).
    "routing": {
        "table": {
            "low": {"model": "sonnet", "effort": "medium", "review": "phase_end"},
            "mid": {"model": "opus", "effort": "medium", "review": "phase_end"},
            "high": {"model": "opus", "effort": "high", "review": "now"},
            "risk": {"model": "opus", "effort": "high", "review": "now"},
        },
    },
    # A step is one logical change: at most this many files, with a done-criterion and a check command.
    "plan": {"max_files": 5},
    # Before a ticket: no new agent past this share of the 5-hour limit (the app's own figure, sampled by the mod).
    "limits": {"five_hour_stop": 90, "sample_max_age_min": 30},
    # Rule: the context never stops the work. `limit` is a fixed mark; past it the
    # orchestrator only reminds the owner in its reports (and again every `remind_min` minutes).
    "context": {"limit": 600000, "warn_share": 0.8, "remind_min": 45},
    "intake": {"summarize_over_chars": 4000},
    # The orchestrator may look something up itself this many times per owner message; a real research goes to the researcher.
    "web": {"main_calls": 2},
    # The observer, two layers: a script counts signs of trouble every `scan_every_min` minutes (no model);
    # the agent is launched only when the script raised a flag, at most once per `agent_every_min` per project.
    "observer": {"scan_every_min": 5, "agent": True, "agent_every_min": 30},
    "questions": {"arbiter_after_min": 30, "renotify_min": 15, "renotify_times": 3},
    # The watchdog (tf-watch): a chat standing still this long with work left is nudged; after `max_nudges` in a row
    # without effect the owner is told instead.
    "watch": {"stall_min": 10, "max_nudges": 3},
    "nemotron": {"models": ["nvidia/nemotron-3.5-lightning:free", "nvidia/nemotron-3-super-120b-a12b:free",
                            "nvidia/nemotron-3-nano-30b-a3b:free"],
                 "key_files": ["~/.taskflow/openrouter.key"], "key_env": ["OPENROUTER_API_KEY", "OPENROUTER_API_KEY_2"]},
    "guard": {"requests_dir": "C:/ProgramData/TaskFlowGuard/requests", "status_dir": "C:/ProgramData/TaskFlowGuard/status"},
    "dispatcher": {"port": 47610},
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else copy.deepcopy(v)
    return out


def _user() -> dict:
    f = paths.config_file()
    if not f.exists():
        return {}
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def load() -> dict:
    return _merge(DEFAULTS, _user())


def update(patch: dict) -> dict:
    """Merge `patch` into the user's file and return the full resulting config."""
    cur = _merge(_user(), patch)
    validate(_merge(DEFAULTS, cur))
    f = paths.config_file()
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(f)
    return load()


class ConfigError(ValueError):
    pass


def _check_slot(where: str, slot: dict) -> None:
    if not isinstance(slot, dict) or slot.get("model") not in MODELS:
        raise ConfigError(f"{where}: the model must be one of {', '.join(MODELS)}")
    if slot.get("effort") not in (None, *EFFORTS):
        raise ConfigError(f"{where}: effort must be one of {', '.join(EFFORTS)} or empty")


def validate(cfg: dict) -> None:
    if cfg["profile"] not in cfg["profiles"]:
        raise ConfigError(f"There is no profile \"{cfg['profile']}\"")
    for name, p in cfg["profiles"].items():
        for role in ROLES:
            if role not in p.get("roles", {}):
                raise ConfigError(f"Profile {name}: role {role} is not set")
            _check_slot(f"{name}.{role}", p["roles"][role])
        if not p.get("ladder"):
            raise ConfigError(f"Profile {name}: the executor ladder is empty")
        for i, slot in enumerate(p["ladder"]):
            _check_slot(f"{name}.ladder[{i}]", slot)
        _check_slot(f"{name}.orchestrator", p.get("orchestrator", {}))
    from . import routing                        # the table rows: models known, Haiku never an executor
    for name, row in (cfg.get("routing", {}).get("table") or {}).items():
        routing.check_row(name, row)
    for m, w in cfg["weights"].items():
        if m not in MODELS or not isinstance(w, (int, float)) or w <= 0:
            raise ConfigError(f"weights.{m}: a positive number is needed")


def profile(cfg: dict | None = None) -> dict:
    cfg = cfg or load()
    return cfg["profiles"][cfg["profile"]]


def set_role(role: str, model: str, effort: str | None = None) -> dict:
    """Change one role (or `orchestrator`) of the active profile."""
    cfg = load()
    if role != "orchestrator" and role not in ROLES:
        raise ConfigError(f"There is no role \"{role}\". Available: orchestrator, {', '.join(ROLES)}")
    slot = _r(model, effort or None)
    _check_slot(role, slot)
    body = {"orchestrator": slot} if role == "orchestrator" else {"roles": {role: slot}}
    return update({"profiles": {cfg["profile"]: body}})


def set_ladder(ladder: list[dict]) -> dict:
    cfg = load()
    slots = [_r(s["model"], s.get("effort") or None) for s in ladder]
    for i, s in enumerate(slots):
        _check_slot(f"ladder[{i}]", s)
    if not slots:
        raise ConfigError("The ladder cannot be empty")
    # a list replaces the old one whole: write it through the user's file directly
    user = _user()
    user.setdefault("profiles", {}).setdefault(cfg["profile"], {})["ladder"] = slots
    validate(_merge(DEFAULTS, user))
    f = paths.config_file()
    f.write_text(json.dumps(user, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return load()


def slot_key(slot: dict) -> str:
    """`opus:medium`, `haiku` — how a model+effort pair is named in statistics."""
    return slot["model"] + (f":{slot['effort']}" if slot.get("effort") else "")
