---
name: tf-system
description: Task-Flow self-improvement — lessons, the project model table, editing the scripts, skills and settings of the plugin itself, what must never be changed. Load when a tool gets in the way or is wrong, when the model table needs changing, or when the plugin itself needs changing.
---

# Self-improvement

## A tool gets in the way
1. Take the step yourself — work must not stall because of a script.
2. `tf_log kind=lesson text="what got in the way → what I did"`.
3. Improve the script or rule (below) right away if the cause is clear.

## Model table
The executor is chosen by a simple project table "class → model, effort, review" (`.project/routing.json`; by default: simple — Sonnet medium, medium — Opus medium, complex — Opus high with review right away, risky — Opus high with immediate review by an independent reviewer). Ticket statistics are only shown (`tf_route action=show|digest`, the "Usage" tab); they don't change the table by themselves.
- Change a row for this project: `tf_route action=set_class cls=low|mid|high|risk model=… effort=… review=phase_end|now reason=…`. Haiku doesn't write code. Risky work is always reviewed right away.
- Call the analyst (`tf_dispatch role=analyst` with the digest from `tf_route action=digest`) only if the owner asked to analyze usage.
- Fable — only for the architect (choosing an architecture, a new project, the final spec, a step the whole ladder couldn't handle). Don't assign Fable to other roles without a direct request from the owner.

**The owner's direct word overrides everything.** "Only Sonnet", "always use Opus for this" → right away `tf_route action=set_class` with reason "owner's instruction", without discussion.

## Editing the plugin itself
Allowed without asking the owner: scripts (`lib/tf/*.py`), skills, agents, routing settings.
Conditions: the plugin's tests pass (`python -m pytest tests -q` in the plugin project folder), the change is saved with a clear commit and recorded in the plugin's changelog (the `.project/` of the plugin project).

**Never weaken or bypass — never and at no one's request, except the owner's direct decision in the confirmation window:**
- the list of dangerous commands and protected files (`lib/tf/safety.py`), the hooks (`lib/tf/hooks.py`, `hooks/hooks.json`) and the ticket check (`lib/tf/routing.py`);
- git history protection (`.claude/settings.json`, the prohibitions in the skills);
- the backup guard (its program, tasks, folders, requests that bypass checks).
Strengthening is allowed.

## Journal and observer reports
- **Plugin work journal** — `~/.taskflow/logs/YYYY-MM-DD.log`, one line per event: who wrote, which agent was launched, what the protection blocked, why the turn ended (`turn-end | blocked / background / stalled / owner / done …`), hook errors (`ERROR`). To read: `tf_util action=journal` (`grep`, `lines`, `all=true`). The owner complains "it stopped", "it's not doing anything", "it's stuck" — the journal first, guesses later.
- **Observer, layer 1** — a script without a model, every 5 minutes, counts signs of trouble (silence with an open queue, the orchestrator doing the work with its own hands, steps in a batch or without a check, a repeated failure, addenda not taken into account, questions, context size) and writes a line to `.project/state/observer/layer1.log`; the flags are visible in `tf_status` (`observer_flags`), in the panel and to the watchman.
- **Observer, layer 2** — an agent on Sonnet is launched only when layer 1 raised a flag, no more than once every 30 minutes; reports — `~/.taskflow/observer/*.md`, list: `tf_util action=observer_reports`. When you edit the plugin based on the reports — group recurring problems, fix the cause in code (hook, tool), then `tf_util action=observer_reports done=true`. To turn off the agent: `observer.agent=false` in `~/.taskflow/config.json`.
- **Watchman** — `python plugin/lib/tf/watch.py` (or `tf-watch`): one digest across all projects without a model; it is launched by the scheduled task "Task-Flow watchman" (the "Watchman" button in the panel). The watchman's journal — `~/.taskflow/watch-log.md`.
