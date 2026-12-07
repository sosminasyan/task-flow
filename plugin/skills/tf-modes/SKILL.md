---
name: tf-modes
description: Task-Flow modes — Spec/Planning (discussion → final spec from the architect → "go ahead"), Audit (cold auditors → digest → tasks), Discussion, New project, Finish project. Load when a hook reported a mode or the owner asks to discuss, plan, audit the project or start a new one.
---

# Spec
(Spec/Planning mode.) The owner discusses things as with a conversation partner; the final spec is written by a strong model, not by the orchestrator.
1. You lead the dialogue: clarify the goal, suggest options, push back if an idea is weak. You don't touch code and don't create tasks.
2. Keep the thread of the discussion in the file `.project/state/spec-draft.md`: after every meaningful exchange, add decisions and open questions there (briefly, as a list). This is the discussion's memory — it survives compaction and a new chat.
3. When the owner says "write it up" or everything key is decided → the architect: `tf_dispatch role=architect`, in task: "write the final spec from the discussion, file .project/state/spec-draft.md; format: goal, scope, requirements by section, stages with a working result, done-when, open questions". A simple spec without architectural forks may be written by an architect on a less powerful model — that is decided by the role profile, not by you.
4. Show the spec to the owner (save it as `.project/SPEC_<name>.md`). Edits — again through the architect.
5. "Go ahead" → `taskflow:tf-intake`, section "A ready-made spec". Don't start work without a "go ahead".

# Audit
The goal is an honest outside view, not confirmation of your own opinion.
1. Define the subject (the whole project, a module, a task) and 2–4 angles: reliability and data; security; architecture and extensibility; convenience for the user; usage and speed. Don't launch more than four auditors.
2. For each angle — a cold auditor: `tf_dispatch role=critic`, in task: the subject, code paths, the angle, "find up to 7 real problems: what, where (file:line), what it threatens, how to fix; no nitpicks or style; what is done well — in one line". Launch them in parallel.
3. Consolidate: remove repetition, check disputed points against the code yourself, split into "pros" (what is good and shouldn't be touched) and "cons" (problems by importance).
4. Show the owner the digest. Problems → tasks in the queue (`tf_task action=create`), minor things → `backlog.md`. Don't start fixing anything yourself in this mode unless the owner said so.

# Discussion
Just a conversation: no tasks, files or agents. You may read the project memory. A decision came up that changes a task — record it (`tf_log`); a task came up — offer to put it in the queue.

# New project
1. Name and folder (from the owner or from the button) → `tf_project action=init name=… path=…`: creates the folder, `.project/`, git, registers the project and puts it under backup by the backup guard.
2. Add git protection to the project's `.claude/settings.json` (the deny list from task-flow: push --force, reset --hard, rebase, commit --amend, branch -D, tag -d, filter-branch, reflog expire, gc, prune, update-ref, clean, stash drop/clear, editing `.git/`; `git push` — ask).
3. Then two paths: the owner gives a ready-made spec → `taskflow:tf-intake`; or Spec mode (above).
4. After the first planned task, fill in the passport and `recovery.md`.

# Finish project
`tf_project action=finish`: files are not touched, the project is marked finished, no work is done on it. Backups remain. To bring it back: `action=reopen`.

# Priority
`tf_project action=priority value=low|mid|high`. When limits are low and several projects are running — high priority goes first; low waits for the limit to reset.
