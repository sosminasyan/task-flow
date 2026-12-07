---
name: tf-intake
description: Taking in the owner's message in Task-Flow — a lossless summary, breaking it into tasks, addenda, rules and "for later", task levels, queue, intake report. Load when new tasks, addenda or a ready-made spec arrive.
---

# Taking in a message

## 1. Summary
- A very long message (~4000+ characters) has already been saved by the hook, which gave you its id: launch the summarizer (`tf_dispatch role=summarizer`, in task — the file and id from the hook's hint), then check completeness: `tf_util action=coverage id=<id> summary=<summary JSON>`. Gaps found — a second pass with their numbers. From then on work from the summary; go to the original (`tf_util action=original`) if a point is unclear.
- Everything the hook didn't mention you summarize yourself, without an agent: remove repetition and filler, but **don't lose a single separate requirement**. Key points in the owner's own words.
- Contradictions: the owner explicitly changed a decision ("no, let's do it differently") → take the latest one. Two different solutions to the same problem with no choice made → pick the better one yourself, record it with `tf_log kind=decision`; ask only if a mistake would be irreversible or cost money.
- **A complaint about a result** ("doesn't work", "that's not it", "bad") → task #1: create it first in the queue and start right away, without discussion.

## 2. Break it into parts
- **A new task** — a separate goal with its own result (one can be done and checked without the other). Subtasks of one goal are phases and steps inside it, not separate tasks.
- **An addendum or fix** to a task in the queue → `tf_log kind=addendum task_id=…` ("what was said → what I changed") and a plan adjustment.
- **A rule** → `.project/RULES.md`, with a date, short and unambiguous. It contradicts an old rule — the owner's newer word wins: replace the old one and mention it in the report. "For all projects" → the global `~/.claude/CLAUDE.md`, section "My rules".
- **For later** ("later", "not now") → a line in `.project/backlog.md`, not taken into work.
- **Find a skill** → `taskflow:tf-skills`. **A question** → answer it.

## 3. Level of each task
- **Small** (`small`) — 1–2 files, the solution is obvious, up to ~50 lines. No approach selection. A plan of one or two steps.
- **Normal** (`normal`) — it's clear how, but several steps or files. A short approach selection, one phase.
- **Complex** (`complex`) — at least one of: several modules; server, database, money, customer data; new architecture or "redo it"; unclear what's best; a mistake is expensive. Full approach selection with cold critique, a plan by phases.

After studying the code, the level may be raised.

## 4. A ready-made spec
If the spec is a ready plan (what and in what order) → lay it out into tasks and phases as is. If it requires weighing architecture → the architect (`tf_dispatch role=architect`) does the breakdown and decisions, and you lay out its answer into the queue.

## 5. Into the store
`tf_task action=create` for each task: title, level, summary, goal ("what we're doing, why. Done when: …"). Order: first what others depend on; then what the owner called urgent; small independent ones — as a batch early on. The plan can be given right away (small ones) or after `tf-approach`.

## 6. Intake report
In the chat, up to ~12 lines: how you understood it (tasks, levels, order), what you postponed, which rules you recorded. Don't wait for approval — get to work right away: for normal and complex tasks `taskflow:tf-approach`, for small ones `taskflow:tf-execute`.
