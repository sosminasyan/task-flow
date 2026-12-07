"""Long owner messages: keep the original, number its sentences, and check mechanically
that a summary lost nothing (every sentence is covered by a requirement or marked as noise)."""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import paths


def messages_dir(root: Path) -> Path:
    d = paths.state_dir(root) / "messages"
    d.mkdir(parents=True, exist_ok=True)
    return d


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?…])\s+|\n+", text)
    out = []
    for p in parts:
        p = p.strip()
        if len(re.sub(r"\W", "", p)) >= 3:      # skip lone punctuation and crumbs
            out.append(p)
    return out


def save_original(root: Path, text: str) -> dict:
    """Store the message; return its id and the numbered file a summarizer reads."""
    d = messages_dir(root)
    n = 1 + max([int(f.stem.split("-")[1]) for f in d.glob("msg-*.txt") if f.stem.split("-")[1].isdigit()] or [0])
    (d / f"msg-{n:04d}.txt").write_text(text, encoding="utf-8", newline="\n")
    sents = split_sentences(text)
    numbered = d / f"msg-{n:04d}.numbered.txt"
    numbered.write_text("\n".join(f"[{i}] {s}" for i, s in enumerate(sents, 1)) + "\n", encoding="utf-8", newline="\n")
    return {"id": n, "chars": len(text), "sentences": len(sents),
            "file": numbered.relative_to(root).as_posix(), "original": (d / f"msg-{n:04d}.txt").relative_to(root).as_posix()}


def original(root: Path, msg_id: int) -> str:
    return (messages_dir(root) / f"msg-{msg_id:04d}.txt").read_text(encoding="utf-8")


def check_coverage(root: Path, msg_id: int, summary: dict | str) -> dict:
    """`summary`: {"requirements": [{"n": 1, "text": "...", "src": [1, 2]}], "noise": [3]}.
    Every sentence number must appear in some `src` or in `noise`."""
    if isinstance(summary, str):
        m = re.search(r"\{.*\}", summary, re.S)
        try:
            summary = json.loads(m.group(0) if m else summary)
        except ValueError:
            return {"ok": False, "error": "The summary must be JSON: {requirements:[{n,text,src:[numbers]}], noise:[numbers]}"}
    if isinstance(summary, list):               # a bare list of requirements
        summary = {"requirements": summary}
    if not isinstance(summary, dict):
        return {"ok": False, "error": "The summary must be JSON: {requirements:[{n,text,src:[numbers]}], noise:[numbers]}"}
    total = len(split_sentences(original(root, msg_id)))
    # a requirement given as plain text is still a requirement — only without its source sentences
    reqs = [r if isinstance(r, dict) else {"n": i, "text": str(r), "src": []}
            for i, r in enumerate(summary.get("requirements") or [], 1)]
    summary = {**summary, "requirements": reqs}
    covered: set[int] = set(int(x) for x in summary.get("noise") or [] if str(x).isdigit())
    empty = []
    for r in reqs:
        src = [int(x) for x in r.get("src") or [] if str(x).isdigit()]
        if not src:
            empty.append(r.get("n"))
        covered |= set(src)
    missed = [i for i in range(1, total + 1) if i not in covered]
    ok = not missed and not empty and bool(reqs)
    out = {"ok": ok, "sentences": total, "requirements": len(reqs), "missed": missed}
    if empty:
        out["without_source"] = empty
        out["format"] = "every requirement needs src — the numbers of the original's sentences: {n, text, src:[1,2]}"
    if ok:
        f = messages_dir(root) / f"msg-{msg_id:04d}.summary.json"
        f.write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
        out["saved"] = f.relative_to(root).as_posix()
    else:
        out["hint"] = "Second pass: add requirements for the missed sentences or put them in noise (only pure repetitions and filler)."
    return out
