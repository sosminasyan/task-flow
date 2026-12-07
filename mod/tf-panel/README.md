# tf-panel — the Task-Flow panel for Claude Desktop

A mod for the `task-flow` 2.1 plugin. Above the prompt it draws the mode buttons
(Development, Continue, Spec / Plan, Audit, Discussion; while work is running — Add,
Urgent, Stop, Stop now), the "Questions (N)" and "Watchman" buttons, a context fill meter
and the weekly limit percentage. "Work is running" means both a live orchestrator turn and agents
still working in the background after that turn: the "Add / Urgent / Stop" buttons stay.

Beside the chat it opens a panel with tabs:

- **Overview** — the task, the queue, what is happening now, what the script observer noticed,
  waiting for a limit reset, the watchman state, context, limits, backups.
- **Agents** — "Now" (who is working, model, step, minutes, calls, tokens, last action)
  and "History"; filters: this project / all, model, today, current task.
- **Usage** — real limits from the app (week, 5 hours), who spends (share of the project's usage
  over 7 days by model, role, day, and the orchestrator's share), usage by task (an estimate), the model table.
- **Models**, **Projects**, **Questions** (answer options, your own answer, answer from the prompt box).

"Watchman" puts the text that turns the watchman on (or off) into the prompt box — add your
wishes and send it yourself.

The mod decides nothing by itself: it reads and writes through the local Task-Flow dispatcher
(`127.0.0.1`, key in `~/.taskflow/token`). If the dispatcher is not running, the mode buttons
still work — they send a message with a mode mark that the plugin understands.

The `/tf` command opens the panel. Checks: `claude plugin validate .` and `claude plugin test .`.
