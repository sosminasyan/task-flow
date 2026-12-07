"""Nemotron through OpenRouter — free models only (a rule). Bulk drafts, log digests,
test data. Never owner-facing Russian text, decisions or anything with secrets:
free endpoints log what they are sent."""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import config

URL = "https://openrouter.ai/api/v1/chat/completions"


class NemotronError(RuntimeError):
    pass


def keys(cfg: dict | None = None) -> list[str]:
    n = (cfg or config.load())["nemotron"]
    out: list[str] = []
    for env in n["key_env"]:
        v = os.environ.get(env, "").strip()
        if v:
            out.append(v)
    for f in n["key_files"]:
        p = Path(os.path.expanduser(f))
        if p.exists():
            out += [ln.strip() for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")]
    return list(dict.fromkeys(out))


def ask(prompt: str, system: str = "", max_tokens: int = 2000, cfg: dict | None = None, timeout: int = 120) -> dict:
    """Try each free model with each key; move to the next key when one is exhausted."""
    cfg = cfg or config.load()
    ks = keys(cfg)
    if not ks:
        raise NemotronError("No OpenRouter key. Put the key(s), one per line, into the file ~/.taskflow/openrouter.key "
                            "or into the OPENROUTER_API_KEY environment variable.")
    models = [m for m in cfg["nemotron"]["models"] if m.endswith(":free")]
    if not models:
        raise NemotronError("The settings have no free models (:free) — paid ones are forbidden by a rule.")
    msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
    last = ""
    for model in models:
        for ki, key in enumerate(ks):
            body = json.dumps({"model": model, "messages": msgs, "max_tokens": max_tokens}).encode()
            for attempt in range(3):
                req = urllib.request.Request(URL, data=body, headers={"Authorization": f"Bearer {key}",
                                                                      "Content-Type": "application/json"})
                try:
                    with urllib.request.urlopen(req, timeout=timeout) as r:
                        data = json.loads(r.read().decode("utf-8"))
                    if data.get("error"):
                        last = str(data["error"].get("message", data["error"]))[:200]
                        break
                    text = (data["choices"][0]["message"].get("content") or "").strip()
                    if text:
                        return {"text": text, "model": model, "key_index": ki, "usage": data.get("usage", {})}
                    last = "empty answer"
                    break
                except urllib.error.HTTPError as e:
                    last = f"HTTP {e.code}"
                    if e.code in (401, 402, 403, 429):     # this key is spent or refused: next key
                        break
                    time.sleep(3 * (attempt + 1))          # 5xx: wait and repeat
                except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError) as e:
                    last = type(e).__name__
                    time.sleep(3 * (attempt + 1))
    raise NemotronError(f"Nemotron is unavailable ({last}). Do this step with a Claude model.")
