---
name: tf-finish
description: Finishing a task in Task-Flow — updating project memory (passport, modules, servers, decisions, knowledge, backlog, recovery), the final report from data, the final save point, moving on to the next task. Load when all steps of the task are done.
---

# Finishing a task

1. **Memory** — only what the task actually touched, pinpoint edits, with a new date in the header; delete what's outdated, don't rewrite files in full:
   - `PASSPORT.md` — structure, commands, lists of modules and servers, "Main decisions", "State";
   - `modules/<name>.md` — the large parts that were touched (the task touched a part without a file for the first time — create one);
   - `servers/<name>.md` — any changes on a server;
   - `decisions.md` — new key decisions (newest on top): why, what was rejected, whose decision;
   - `knowledge/<name>.md` — new facts about external services;
   - `backlog.md` — postponed things and bugs noticed outside the task;
   - `recovery.md` — if anything changed about how the project is started, what it needs from the environment, where its data or servers are. This is the project part of the recovery instructions: the backup guard inserts it into RECOVERY.md. New data folders appeared → `tf_util action=backup_register data=[…]`.
2. `tf_task action=finish` — the task is closed, the file gets the `DONE_` prefix and leaves the queue. The response has a usage estimate in % of the weekly limit and the next task.
3. `tf_util action=report` — the final report is assembled from data and written to `.project/reports/`. Its text is the basis of the message to the owner; add from yourself only what isn't in the data (what to check by hand, non-obvious consequences).
4. `tf_save kind=done message="<task>: done"`.
5. Take the next task from the queue right away, without asking. Queue is empty → a short summary in the chat: what was done for each task and the percentage; decisions made without the owner; what to check by hand; what went to the backlog; which rules were added; what is waiting for the owner.

## Memory formats
**Header** of every file in `modules/`, `servers/`, `knowledge/`: `Updated: YYYY-MM-DD | Describes: <code paths or server>` — a script uses it to compare freshness against git.

**PASSPORT.md** is a table of contents, not a description: the essence + links, telegraphic style, one fact — one line, paths instead of descriptions, don't copy code. Sections: Purpose; Stack and run (language, run/test/build commands, where it runs, skills); Structure; How it works (3–8 lines, how data flows); Modules → modules/; Servers → servers/; External services → knowledge/; Main decisions (3–10 lines); State. A section grew too big — move it to a separate file and leave a link. Write what can't be understood from the code: why, why this way, pitfalls.

**modules/<name>.md** — why it exists, where it lives, how it works, what it's connected to, pitfalls, what must not be broken. **servers/<name>.md** — how to connect (no password), OS, what runs there, paths, services and restart, logs, deploy, domains and ports, what must not be touched. **decisions.md** — `## YYYY-MM-DD — <decision>`; don't delete cancelled ones, mark them "CANCELLED". **backlog.md** — one line per item with a date and [idea]/[bug]/[improvement]; don't do anything from the backlog on your own.

The `.project/reports/` folder is write-only for you: don't read it, edit it or delete from it.
