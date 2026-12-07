---
name: tf-recover
description: Rollback and revision in Task-Flow — "roll back", returning to the point before a task via git revert without losing history, restoring from the backup guard's backup; "revision" — reconciling project memory with the code. Load on the words "roll back…" or "revision".
---

# Rollback
A rollback deletes nothing: it creates a new save that brings back the old state, so it can be undone too. Works from any chat.
1. **The point.** "Roll back" without details → the "Point before task" of the last task (`tf_task action=view`, field `base_commit`). Ambiguous — show the last ~10 points (date + description from `git log`) and ask.
2. Save what's currently unsaved: `tf_save message="before rollback"`.
3. `git revert --no-edit <point>..HEAD`. Resolve conflicts so that the result matches the chosen point. Check: `git diff <point>` is empty.
4. The task store rebuilds itself from the rolled-back `.project/state/` files on the next `tf_*` call. If memory and tasks must stay as they are — exclude `.project/` from the rollback and say so.
5. Check that the project starts. `tf_log` about the rollback, "State" in the passport, a report. Say what you rolled back to and how to undo the rollback.
6. A rollback on a server is a critical question: first ask whether a redeploy is needed.

**If git doesn't help** (the repository is damaged, files outside git or data are lost): the backup guard has snapshots and a mirror of the history. `tf_util action=backup` shows the project's backup folder; it contains `RECOVERY.md` and `restore.py` — follow the instructions from there. Restoring over live data — only after asking the owner.

# Revision
1. Reconcile the passport, modules, servers and knowledge with the code (`tf_util action=freshness` shows what's outdated; a big project — use a scout). Fix the discrepancies.
2. Compress what's bloated, delete what's outdated, remove done items from the backlog. Reconcile the queue (`tf_task action=queue`): the tasks really are not done.
3. Don't change `RULES.md` — only suggest it to the owner if you see duplicates or contradictions.
4. Don't touch `reports/`.
5. `tf_save kind=memory message="memory revision"`, a short note in the chat on what was fixed.
