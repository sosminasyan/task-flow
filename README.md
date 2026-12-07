# Task-Flow

Task-Flow helps Claude build large projects with very little human involvement.
It is a Claude Code plugin plus a Claude Desktop mod. Claude gets persistent project memory and a task store. The plugin picks a model for each step and keeps git history safe. It also tracks usage limits and keeps work going after a chat stops.

This repository holds four independent parts:

| Part | Folder | What it does |
|---|---|---|
| Plugin `taskflow` | `plugin/` | Phase skills, agents, hooks, task store, table-based model routing, git protection, usage tracking, observer, watchman |
| Mod `tf-panel` | `mod/tf-panel/` | Mode buttons above the prompt, context meter, a panel with tabs, the **Watchman** button |
| Dispatcher | `plugin/lib/tf/dispatcher.py` | Local API for the mod (starts by itself). Every 5 minutes a script checks your projects |
| Backup guard | `guard/` | Backs up all your projects. It runs on its own, even when Claude is closed |

## Requirements
- Windows 10/11
- Python 3.11+, available as `python`. No extra packages are needed.
- Git
- Claude Desktop with Claude Code

## Install

### 1. Plugin and panel (one command each)
Run these in a terminal:

```
claude plugin marketplace add sosminasyan/task-flow
claude plugin install taskflow@task-flow
claude plugin install tf-panel@task-flow
```

### First run (important)
1. **Restart Claude Desktop.** The panel mod is loaded when the app starts.
2. **Open a new chat in your project folder and send any message**, for example a first task.
   The plugin's start hook launches the dispatcher. Until then the panel shows
   "The dispatcher has not run yet". The mode buttons still work without it.
3. The Task-Flow band shows up above the prompt. `/tf` or the **Panel** button opens the panel.
4. A folder becomes a Task-Flow project on your first task: write it and press **Development**.
   Project memory (`.project/`) is created automatically.
   You can also add a project in the panel: **Projects** → name + folder → **Create project**.
5. Optional: press **Watchman**. It puts the setup text into the prompt. **You must send that message yourself** to turn the watchman on. The same goes for turning it off.

Update later with:

```
claude plugin marketplace update task-flow
```

### 2. Backup guard (optional, once)
The guard runs as a Windows scheduled task. The installer asks for administrator rights.

```
git clone https://github.com/sosminasyan/task-flow.git
cd task-flow
powershell -ExecutionPolicy Bypass -File guard\install.ps1
```

By default backups go to `C:\TaskFlowBackups`. A different disk is safer: add `-BackupRoot "E:\backups"`.

What the guard does:
- **Snapshots** of every registered project. Task-Flow projects register themselves.
- **A git mirror** of each project's history.
- **Alerts** as Windows notifications, for example when the disk is low or the guard was restarted.
- **Retention**: old snapshots are cleaned up.
- After each snapshot it writes `RECOVERY.md` and `restore.py` into the backup folder, so you can restore even without this repository.
  Example: `python restore.py restore --snapshot latest --to C:\Restored\MyProject`.
Remove the guard with `guard\uninstall.ps1`. Your backups are kept.
See [guard/README.md](guard/README.md) for all options, including watching extra backup folders through `config.json`.

## How a model is chosen
Each plan step gets a model from a table based on how hard the step is. There is no formula and no statistics.

| Step class | Model | Review |
|---|---|---|
| simple (`low`) | Sonnet, medium | at the end of the phase |
| medium (`mid`) | Opus, medium | at the end of the phase |
| complex (`high`) | Opus, high | right away |
| risky (`risk`: data, money, security) | Opus, high | right away, by an independent reviewer |

- If a step fails, the next try runs one rung higher: Sonnet → Opus medium → Opus high → Opus xhigh, then the architect.
- Haiku never writes code. It only scouts.
- The architect is called rarely, for the hardest decisions: architecture, a new project, the final spec, or a step the whole ladder could not do.
- The **Models** tab shows statistics but never moves the table.
- A project can have its own table in `.project/routing.json`, written via `tf_route` with a reason. Review of risky steps cannot be turned off.

## Rules the plugin enforces
- A plan step touches at most 5 files and has a "done when" condition and a check. Otherwise the plan is rejected with "split into steps".
- Work is accepted (`tf_result pass`) only after a check (`tf_check`), or with the note "check not possible: <reason>".
- A phase is committed only after its review is closed.
- Agents in a project run only with a ticket. The only exception is an agent with no ticket started by the **Audit** button or by the owner's own words "run the agent directly".
- The plugin does not stop to ask for permission. When it needs the owner, the question goes to the panel and to a Windows notification. Work that does not depend on the answer keeps going.

## No Max subscription?
Open the panel (the **Panel** button or `/tf`) → **Models** tab → **Economy** profile. Its ladder is Sonnet → Opus medium → Opus high.
You can change any role and any table row there too.

## Daily use
- Type a task and press **Development**, or just press Enter and the mode is detected automatically.
- **Continue** picks up where work stopped, even in a new chat.
- While Claude works:
  - **Add**: taken into account at the next step.
  - **Urgent**: runs first, before the current turn ends.
  - **Stop**: finishes the step and saves.
  - **Stop now**.
- A status line above the prompt shows what is happening: orchestrator working, agents working in the background, waiting for you, waiting for the limit reset, or stopped with work left.
- **Windows notifications** fire in these cases:
  - the owner is asked a question (repeated after 15 minutes);
  - a chat waits for a confirmation;
  - the 5-hour limit runs out;
  - the queue is done;
  - the watchman cannot wake a chat.
- The **Usage** tab reads chat logs in `~/.claude/projects`. It shows shares by model, role and day, and the orchestrator's share.
- The **Agents** tab has "Now" and "History" views with filters by task, model and day.
- Plugin log: `~/.taskflow/logs/YYYY-MM-DD.log`.

## Observer
- **Layer 1** is a script with no model. It runs every 5 minutes (from the dispatcher) and at the end of every turn. It looks for:
  - a stalled queue or silence;
  - the orchestrator doing work itself;
  - steps with no check;
  - repeated failures;
  - forgotten additions.

  It writes a line to `.project/state/observer/layer1.log` and shows flags in the panel.
- **Layer 2** is a Sonnet agent. It runs only when there are flags, at most once every 30 minutes.

## Watchman
The **Watchman** button in the panel puts text into the prompt. That text creates a scheduled task `tf-watchdog` (Sonnet, every 10 minutes). Each run executes one command:

```
python plugin/lib/tf/watch.py
```

If all is well, the run ends with one line.
- If a chat stopped with work still in the queue, the watchman sends it "continue". After three tries with no effect it notifies the owner and stops trying.
- It never nudges a chat that is waiting for a limit, a confirmation or an owner's answer.
- When everything is done, the interval becomes 30 minutes.

Once an hour it writes a line to `~/.taskflow/watch-log.md`.
To turn it off, use the **Watchman** button, or disable the `tf-watchdog` task in the list of scheduled tasks.

## Free OpenRouter models (optional)
For rough drafts you can use free OpenRouter models. Put your key in `~/.taskflow/openrouter.key` (one key per line) or set `OPENROUTER_API_KEY`. Only free (`:free`) models are ever used.

## Language
The code, prompts and UI are in English. Claude talks to you in the language you write in.

## Security
- The dispatcher listens only on `127.0.0.1`. Every request needs a random key stored in `~/.taskflow/token`.
- Hooks block destructive git commands (force push, hard reset, history rewrites) and dangerous system commands.
- Keys, tokens and other secrets are never stored in this repository. Keep them in `~/.taskflow/` or in environment variables.
- The backup guard runs with administrator rights. Read `guard/install.ps1` before you run it.

## Tests
```
python -m pytest tests -q
python -m pytest guard/tests -q
claude plugin validate mod/tf-panel
claude plugin test mod/tf-panel
```

## License
[MIT](LICENSE)
